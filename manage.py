#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import warnings
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from smarth_xerox import config
from smarth_xerox.accounts import create_super_admin, log_action, normalized_email, setup_shop
from smarth_xerox.cache import CACHE
from smarth_xerox.db import atomic, close_pools, connect, migrate
from smarth_xerox.jobs import process_next_db_job, process_next_redis_job, worker_loop
from smarth_xerox.observability import configure_logging
from smarth_xerox.security import password_hash
from smarth_xerox.signin import clear_two_step

BUNDLE_VERSION = 1
BUNDLE_DB = "database.sqlite3"
BUNDLE_DOCS = "documents"
BUNDLE_MANIFEST = "manifest.json"
BUNDLE_ENC = "bundle.enc"
BUNDLE_ENC_META = "encryption.json"
_ENC_MAGIC = b"BQENC01\x00"
_ENC_CHUNK_BYTES = 1024 * 1024
RESTORE_DB = "xerox.sqlite3"
RESTORE_DOCS = "private-documents"


def _regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _real_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _new_directory(path: Path) -> Path:
    path = path.expanduser().absolute()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700)  # Exclusive: never reuse or overwrite an existing directory.
    return path


def _safe_output(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.resolve().is_relative_to(config.STORAGE.resolve()):
        raise ValueError("The output must be outside the live private document directory.")
    if path.resolve() == config.DATABASE.resolve():
        raise ValueError("The output must not be the live database.")
    return path


def _open_db(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    if not _regular_file(path):
        raise ValueError(f"Database is missing or is not a regular file: {path}")
    # For a live SQLite source, include committed WAL frames. Immutable mode is
    # reserved for the standalone copies produced by _backup_database.
    uri = path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _check_database(conn: sqlite3.Connection) -> None:
    if [row[0] for row in conn.execute("PRAGMA integrity_check")] != ["ok"]:
        raise ValueError("SQLite integrity check failed.")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign-key check failed.")


def _backup_database(source: Path, destination: Path) -> None:
    """Create a private standalone SQLite snapshot without modifying the source."""
    if not _regular_file(source):
        raise ValueError(f"Database is missing or is not a regular file: {source}")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(Path(str(destination) + suffix).exists() or Path(str(destination) + suffix).is_symlink()
           for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("The backup destination has existing SQLite sidecar files.")
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(_open_db(source)) as original, closing(sqlite3.connect(destination, timeout=10)) as target:
            # The backup API copies committed records, including committed WAL data.
            # Limit retries if a busy live DB continually prevents a snapshot.
            attempts = 0

            def progress(status: int, _remaining: int, _total: int) -> None:
                nonlocal attempts
                if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    attempts += 1
                    if attempts >= 40:
                        raise ValueError("Database is busy; stop the service and try again.")

            original.backup(target, pages=128, progress=progress, sleep=0.25)
            target.execute("PRAGMA journal_mode=DELETE")
            _check_database(target)
            target.commit()
        with destination.open("rb") as handle:
            os.fsync(handle.fileno())
    except Exception:
        destination.unlink(missing_ok=True)
        # Only sidecars created by this invocation can exist: pre-existing ones were rejected.
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(destination) + suffix).unlink(missing_ok=True)
        raise


def _copy_private_file(source: Path, destination: Path) -> None:
    if not _regular_file(source):
        raise ValueError(f"Refusing non-regular backup file: {source}")
    # Refuse symlinks at open time on platforms that support O_NOFOLLOW.
    fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as original:
        if not stat.S_ISREG(os.fstat(original.fileno()).st_mode):
            raise ValueError(f"Refusing non-regular backup file: {source}")
        out_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(out_fd, "wb") as target:
            shutil.copyfileobj(original, target, length=1024 * 1024)
            target.flush()
            os.fsync(target.fileno())


def _raise_walk_error(error: OSError) -> None:
    raise error


def _walk_storage(root: Path):
    """Yield actual directories and regular files only, without following links."""
    if not _real_directory(root):
        raise ValueError(f"Refusing non-directory or symlink storage tree: {root}")
    for directory, names, files in os.walk(root, followlinks=False, onerror=_raise_walk_error):
        current = Path(directory)
        for name in sorted(names):
            path = current / name
            if not _real_directory(path):
                raise ValueError(f"Refusing symlink or special directory in storage: {path.relative_to(root)}")
            yield path, True
        for name in sorted(files):
            path = current / name
            if not _regular_file(path):
                raise ValueError(f"Refusing symlink or special file in storage: {path.relative_to(root)}")
            yield path, False


def _copy_storage(source: Path, destination: Path, *, allow_missing: bool = False) -> None:
    destination.mkdir(mode=0o700)
    if allow_missing and not source.exists() and not source.is_symlink():
        return
    for path, directory in _walk_storage(source):
        target = destination / path.relative_to(source)
        if directory:
            target.mkdir(mode=0o700)
        else:
            _copy_private_file(path, target)


def _fingerprint(path: Path) -> dict:
    if not _regular_file(path):
        raise ValueError(f"Expected a regular backup file: {path}")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(block)
            digest.update(block)
    return {"size_bytes": size, "sha256": digest.hexdigest()}


def _inventory(database: Path, documents: Path) -> dict[str, dict]:
    files = {BUNDLE_DB: _fingerprint(database)}
    for path, directory in _walk_storage(documents):
        if not directory:
            name = BUNDLE_DOCS + "/" + path.relative_to(documents).as_posix()
            files[name] = _fingerprint(path)
    return files


def _component(value: str) -> bool:
    return bool(value) and value not in (".", "..") and "/" not in value and "\\" not in value


def _check_document_references(database: Path, fingerprints: dict[str, dict]) -> None:
    """Require each non-expired document row to have the expected private bytes."""
    with closing(_open_db(database, immutable=True)) as conn:
        _check_database(conn)
        for shop_id, storage_name, size_bytes in conn.execute(
            "SELECT shop_id, storage_name, size_bytes FROM documents"
        ):
            if storage_name.startswith("expired-"):
                continue
            if not _component(shop_id) or not _component(storage_name):
                raise ValueError("A database document has an unsafe storage reference.")
            key = f"{BUNDLE_DOCS}/{shop_id}/{storage_name}"
            if key not in fingerprints or fingerprints[key]["size_bytes"] != size_bytes:
                # Do not print original names or customer identifiers in maintenance output.
                raise ValueError("A database document is missing from storage or has a mismatched size.")


def _resolve_backup_key() -> str:
    key = os.getenv("SMX_BACKUP_KEY", "").strip()
    if not key:
        file_path = os.getenv("SMX_BACKUP_KEY_FILE", "").strip()
        if file_path:
            key = Path(file_path).read_text(encoding="utf-8").strip()
    if not key:
        key = config.BACKUP_KEY.strip()
    if len(key) < 16:
        raise ValueError("Encrypted backup operations require SMX_BACKUP_KEY (at least 16 characters).")
    return key


def _derive_backup_aes_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=32768,
        r=8,
        p=1,
        dklen=32,
        maxmem=64 * 1024 * 1024,
    )


def _encrypt_tar_stream(src_archive: Path, dst_enc: Path, passphrase: str) -> None:
    salt = secrets.token_bytes(16)
    nonce_prefix = secrets.token_bytes(8)
    aes = AESGCM(_derive_backup_aes_key(passphrase, salt))
    with os.fdopen(os.open(dst_enc, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(_ENC_MAGIC)
        out.write(salt)
        out.write(nonce_prefix)
        with src_archive.open("rb") as src:
            idx = 0
            current = src.read(_ENC_CHUNK_BYTES)
            while True:
                nxt = src.read(_ENC_CHUNK_BYTES)
                flags = 1 if not nxt else 0
                nonce = nonce_prefix + idx.to_bytes(4, "big")
                aad = _ENC_MAGIC + idx.to_bytes(4, "big") + bytes([flags])
                ciphertext = aes.encrypt(nonce, current, aad)
                out.write(bytes([flags]))
                out.write(len(ciphertext).to_bytes(4, "big"))
                out.write(ciphertext)
                if flags == 1:
                    break
                current = nxt
                idx += 1
        out.flush()
        os.fsync(out.fileno())


def _decrypt_tar_stream(src_enc: Path, dst_archive: Path, passphrase: str) -> None:
    if not _regular_file(src_enc):
        raise ValueError("Encrypted backup payload is missing or not a regular file.")
    fd = os.open(src_enc, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        header = handle.read(len(_ENC_MAGIC) + 24)
        if len(header) != len(_ENC_MAGIC) + 24 or header[:len(_ENC_MAGIC)] != _ENC_MAGIC:
            raise ValueError("Invalid encrypted backup header.")
        salt = header[len(_ENC_MAGIC):len(_ENC_MAGIC) + 16]
        nonce_prefix = header[len(_ENC_MAGIC) + 16:]
        aes = AESGCM(_derive_backup_aes_key(passphrase, salt))
        with os.fdopen(os.open(dst_archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            idx = 0
            saw_final = False
            while not saw_final:
                meta = handle.read(5)
                if len(meta) != 5:
                    raise ValueError("Encrypted backup stream is truncated.")
                flags = meta[0]
                if flags not in (0, 1):
                    raise ValueError("Invalid encrypted backup frame flags.")
                ct_len = int.from_bytes(meta[1:5], "big")
                if ct_len < 16 or ct_len > _ENC_CHUNK_BYTES + 64:
                    raise ValueError("Invalid encrypted backup frame size.")
                ciphertext = handle.read(ct_len)
                if len(ciphertext) != ct_len:
                    raise ValueError("Encrypted backup frame is incomplete.")
                nonce = nonce_prefix + idx.to_bytes(4, "big")
                aad = _ENC_MAGIC + idx.to_bytes(4, "big") + bytes([flags])
                try:
                    plaintext = aes.decrypt(nonce, ciphertext, aad)
                except InvalidTag as exc:
                    raise ValueError("Backup decryption failed: wrong key or corrupted ciphertext.") from exc
                out.write(plaintext)
                saw_final = flags == 1
                idx += 1
            if handle.read(1):
                raise ValueError("Encrypted backup contains unexpected trailing bytes.")
            out.flush()


def _safe_extract_tar(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                raise ValueError("Encrypted backup archive contains an unsafe path.")
            target = (root / rel).resolve()
            if not target.is_relative_to(root):
                raise ValueError("Encrypted backup archive escapes destination directory.")
            if member.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise ValueError("Unable to read archived backup member.")
                with extracted, os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                    shutil.copyfileobj(extracted, out, length=1024 * 1024)
            else:
                raise ValueError("Encrypted backup archive contains unsupported special file or symlink.")


def _write_plain_bundle(destination: Path) -> dict:
    db_path = destination / BUNDLE_DB
    doc_path = destination / BUNDLE_DOCS
    _backup_database(config.DATABASE, db_path)
    _copy_storage(config.STORAGE, doc_path, allow_missing=True)
    files = _inventory(db_path, doc_path)
    _check_document_references(db_path, files)
    manifest = {
        "format": "copera-backup",
        "version": BUNDLE_VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "consistency": "operator-confirmed-service-stopped",
        "files": files,
    }
    # A manifest is written last; partial bundles are never considered valid.
    manifest_path = destination / BUNDLE_MANIFEST
    with os.fdopen(os.open(manifest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as out:
        json.dump(manifest, out, sort_keys=True, indent=2)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    return _verify_plain_bundle(destination)


def _verify_plain_bundle(source: Path) -> dict:
    if {p.name for p in source.iterdir()} != {BUNDLE_DB, BUNDLE_DOCS, BUNDLE_MANIFEST}:
        raise ValueError("Backup is incomplete or contains unexpected top-level files.")
    manifest_path = source / BUNDLE_MANIFEST
    if not _regular_file(manifest_path):
        raise ValueError("Backup manifest is not a regular file.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("format") != "copera-backup"
            or manifest.get("version") != BUNDLE_VERSION
            or not isinstance(manifest.get("files"), dict)):
        raise ValueError("Unsupported or invalid backup manifest.")
    files = _inventory(source / BUNDLE_DB, source / BUNDLE_DOCS)
    if files != manifest["files"]:
        raise ValueError("Backup file inventory or SHA-256 verification failed.")
    _check_document_references(source / BUNDLE_DB, files)
    return manifest


def _is_encrypted_bundle(source: Path) -> bool:
    return {p.name for p in source.iterdir()} == {BUNDLE_ENC, BUNDLE_ENC_META}


def _decrypt_bundle_into(source: Path, dest_dir: Path) -> Path:
    meta_path = source / BUNDLE_ENC_META
    if not _regular_file(meta_path):
        raise ValueError("Encrypted backup metadata is missing or invalid.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if (not isinstance(meta, dict) or meta.get("format") != "copera-backup-encrypted"
            or meta.get("version") != BUNDLE_VERSION or meta.get("cipher") != "AES-256-GCM"):
        raise ValueError("Unsupported or invalid encrypted backup metadata.")
    archive = dest_dir / "decrypted.tar.gz"
    plain_dir = dest_dir / "plain"
    plain_dir.mkdir(mode=0o700)
    _decrypt_tar_stream(source / BUNDLE_ENC, archive, _resolve_backup_key())
    _safe_extract_tar(archive, plain_dir)
    return plain_dir


def backup_bundle(output: Path, *, service_stopped: bool, encrypt: bool = False) -> dict:
    """Copy a coordinated DB + filesystem snapshot from a quiesced application."""
    if not service_stopped:
        raise ValueError("Stop all Blue Quire instances and writers first, then use --service-stopped.")
    passphrase = _resolve_backup_key() if encrypt else ""
    destination = _safe_output(output)
    if config.STORAGE.resolve().is_relative_to(destination.resolve()):
        raise ValueError("The backup destination must not contain the source storage directory.")
    destination = _new_directory(destination)
    try:
        if not encrypt:
            return _write_plain_bundle(destination)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".bq-backup-") as stage_tmp:
            os.chmod(stage_tmp, 0o700)
            stage_root = Path(stage_tmp)
            plain_dir = stage_root / "plain"
            plain_dir.mkdir(mode=0o700)
            _write_plain_bundle(plain_dir)
            archive = stage_root / "bundle.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                tf.add(plain_dir / BUNDLE_DB, arcname=BUNDLE_DB, recursive=False)
                tf.add(plain_dir / BUNDLE_DOCS, arcname=BUNDLE_DOCS, recursive=True)
                tf.add(plain_dir / BUNDLE_MANIFEST, arcname=BUNDLE_MANIFEST, recursive=False)
            _encrypt_tar_stream(archive, destination / BUNDLE_ENC, passphrase)
        meta = {
            "format": "copera-backup-encrypted",
            "version": BUNDLE_VERSION,
            "cipher": "AES-256-GCM",
            "kdf": "scrypt-32768-8-1",
            "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with os.fdopen(os.open(destination / BUNDLE_ENC_META, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as out:
            json.dump(meta, out, sort_keys=True, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        return verify_bundle(destination)
    except Exception:
        shutil.rmtree(destination)
        raise


def verify_bundle(source: Path) -> dict:
    source = source.expanduser().absolute()
    if not _real_directory(source):
        raise ValueError("Backup source must be an actual directory, not a symlink.")
    if _is_encrypted_bundle(source):
        with tempfile.TemporaryDirectory(prefix=".bq-verify-") as tmp:
            os.chmod(tmp, 0o700)
            plain_dir = _decrypt_bundle_into(source, Path(tmp))
            return _verify_plain_bundle(plain_dir)
    return _verify_plain_bundle(source)


def _restore_plain_bundle(plain_source: Path, output: Path) -> dict:
    manifest = _verify_plain_bundle(plain_source)
    destination = _safe_output(output)
    if destination.resolve().is_relative_to(plain_source.resolve()) or plain_source.resolve().is_relative_to(destination.resolve()):
        raise ValueError("The restore destination must be separate from the backup source.")
    destination = _new_directory(destination)
    try:
        db_path = destination / RESTORE_DB
        doc_path = destination / RESTORE_DOCS
        _copy_private_file(plain_source / BUNDLE_DB, db_path)
        _copy_storage(plain_source / BUNDLE_DOCS, doc_path)
        files = _inventory(db_path, doc_path)
        if files != manifest["files"]:
            raise ValueError("Restored files do not match the backup manifest.")
        _check_document_references(db_path, files)
        return manifest
    except Exception:
        shutil.rmtree(destination)
        raise


def restore_bundle(source: Path, output: Path) -> dict:
    """Restore into a *new* data directory; never overwrite a live installation."""
    source = source.expanduser().absolute()
    if not _real_directory(source):
        raise ValueError("Backup source must be an actual directory, not a symlink.")
    destination = _safe_output(output)
    if destination.resolve().is_relative_to(source.resolve()) or source.resolve().is_relative_to(destination.resolve()):
        raise ValueError("The restore destination must be separate from the backup source.")
    if _is_encrypted_bundle(source):
        with tempfile.TemporaryDirectory(prefix=".bq-restore-") as tmp:
            os.chmod(tmp, 0o700)
            plain_dir = _decrypt_bundle_into(source, Path(tmp))
            return _restore_plain_bundle(plain_dir, destination)
    return _restore_plain_bundle(source, destination)


def _prompt_password(label: str) -> str:
    if not sys.stdin.isatty():
        raise ValueError("Use an interactive terminal for password entry. Do not pipe passwords or place them on the command line.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass(label)
            confirm = getpass.getpass("Confirm password: ")
        except getpass.GetPassWarning as exc:
            raise ValueError("Secure password input is unavailable in this terminal.") from exc
    if password != confirm:
        raise ValueError("Passwords did not match.")
    return password


def reset_user_password(conn: sqlite3.Connection, email: str, password: str) -> int:
    """Local operator recovery: replace a verifier, revoke all sessions, audit atomically."""
    clean_email = normalized_email(email)
    hashed = password_hash(password)
    with atomic(conn):
        user = conn.execute("SELECT id, disabled FROM users WHERE email=? COLLATE NOCASE", (clean_email,)).fetchone()
        if not user:
            raise ValueError("No user matches the supplied email address.")
        if user["disabled"]:
            raise ValueError("This user is disabled. Review their account status; offline recovery does not bypass suspension.")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user["id"]))
        clear_two_step(conn, user["id"])  # recovery also covers a lost phone
        revoked = conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],)).rowcount
        log_action(conn, None, None, "account.password_reset_offline", "user", user["id"],
                   {"sessions_revoked": revoked})
    return revoked


def _offline_recovery(service_stopped: bool) -> None:
    if not service_stopped:
        raise ValueError("Stop all Blue Quire instances and writers first, then use --service-stopped.")
    if not _regular_file(config.DATABASE):
        raise ValueError("The configured Blue Quire database does not exist.")
    if not sys.stdin.isatty():
        raise ValueError("Use an interactive terminal for recovery; never put credentials on the command line.")
    email = input("Exact account email: ").strip()
    password = _prompt_password("New password (12–256 characters): ")
    with closing(connect()) as conn:
        revoked = reset_user_password(conn, email, password)
    print(f"Password replaced; {revoked} existing session(s) revoked and two-step sign-in turned off. The account's role and status are unchanged.")


def _account_command(command: str) -> None:
    migrate()
    with closing(connect()) as conn:
        if command == "setup":
            name = input("Shop name: ").strip()
            slug = input("Public URL slug (lowercase, e.g. campus-copy): ").strip()
            email = input("Owner email: ").strip()
            owner_name = input("Owner name: ").strip() or "Shop owner"
            address = input("Shop address (optional): ").strip()
            phone = input("Shop phone (optional): ").strip()
            password = _prompt_password("Owner password (12–256 characters): ")
            with atomic(conn):
                shop_id, _ = setup_shop(conn, name, slug, email, password, owner_name, address, phone)
            print(f"Shop initialized ({shop_id[:8]}). Set rates in the owner dashboard before accepting orders.")
        else:
            email = input("Platform admin email: ").strip()
            name = input("Platform admin name: ").strip() or "Platform admin"
            password = _prompt_password("Password (12–256 characters): ")
            with atomic(conn):
                admin_id = create_super_admin(conn, email, name, password)
            print(f"Platform admin created ({admin_id[:8]}).")


def _run_worker(*, once: bool = False, poll_interval: float = 1.0) -> int:
    configure_logging()
    migrate()
    stop_event = threading.Event()
    processed = 0

    def _stop(_signum, _frame):
        stop_event.set()

    previous_sigterm = signal.signal(signal.SIGTERM, _stop)
    previous_sigint = signal.signal(signal.SIGINT, _stop)
    try:
        if once:
            while process_next_redis_job(timeout_seconds=1) or process_next_db_job("cli-once"):
                processed += 1
        else:
            worker_loop(stop_event, poll_interval=max(0.1, poll_interval))
        return processed
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)
        close_pools()
        CACHE.close()


def _postgres_tool(tool: str, *arguments: str) -> None:
    from psycopg.conninfo import conninfo_to_dict
    details = conninfo_to_dict(config.DATABASE_URL)
    names = {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD", "dbname": "PGDATABASE", "sslmode": "PGSSLMODE", "options": "PGOPTIONS"}
    # Passed as environment, because a command line is visible to other programs.
    connection = {names[key]: str(value) for key, value in details.items() if key in names}
    try:
        result = subprocess.run([tool, *arguments], env=os.environ | connection, capture_output=True, text=True)
    except FileNotFoundError:
        raise ValueError(f"{tool} is not installed. Install the PostgreSQL client, the same version as the server or newer.") from None
    if result.returncode:
        raise ValueError(f"{tool} failed: {result.stderr.strip()[-600:]}")


def _postgres_counts() -> tuple[str, dict[str, int]]:
    with closing(connect()) as conn:
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
        tables = [row[0] for row in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ? "
                                                 "AND table_type = 'BASE TABLE' ORDER BY table_name", (schema,)).fetchall()]
        return schema, {table: conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables}


def backup_postgres(output: Path) -> int:
    """One file with every record and uploaded document. Safe while the site is running."""
    output = output.expanduser().absolute()
    if output.exists():
        raise ValueError("The output already exists. Choose a new file name.")
    schema, counts = _postgres_counts()
    if "orders" not in counts:
        raise ValueError("This database holds no Blue Quire tables.")
    partial = output.with_name(output.name + ".partial")
    try:
        _postgres_tool("pg_dump", "--format=custom", "--no-owner", "--no-privileges", f"--schema={schema}", f"--file={partial}")
        _postgres_tool("pg_restore", f"--file={os.devnull}", str(partial))  # Reads the whole file, so damage shows now.
        partial.rename(output)
    finally:
        partial.unlink(missing_ok=True)
    return output.stat().st_size


def restore_postgres(source: Path) -> dict[str, int]:
    """Only into a database without Blue Quire tables. All of it is restored, or nothing."""
    if not _regular_file(source):
        raise ValueError("The backup file was not found.")
    if config.DATABASE_URL and _postgres_counts()[1]:
        raise ValueError("The target database already has tables. Restore into a new, empty database.")
    from psycopg.conninfo import conninfo_to_dict
    _postgres_tool("pg_restore", "--exit-on-error", "--single-transaction", "--no-owner", "--no-privileges",
                   f"--dbname={conninfo_to_dict(config.DATABASE_URL)['dbname']}", str(source))
    return _postgres_counts()[1]


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Blue Quire maintenance commands")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("setup", help="create the first shop and owner account")
    subparsers.add_parser("create-super-admin", help="create a platform administrator")
    recovery_parser = subparsers.add_parser("reset-password", help="offline operator-only account recovery; revokes existing sessions")
    recovery_parser.add_argument("--service-stopped", action="store_true", help="confirm all application writers are stopped")
    backup_parser = subparsers.add_parser("backup", help="create a database-only SQLite snapshot")
    backup_parser.add_argument("--output", required=True, type=Path, help="new destination file (not overwritten)")
    bundle_parser = subparsers.add_parser("backup-bundle", help="back up the database and all private document files")
    bundle_parser.add_argument("--output", required=True, type=Path, help="new destination directory")
    bundle_parser.add_argument("--service-stopped", action="store_true", help="confirm all application writers are stopped")
    bundle_parser.add_argument("--encrypt", action="store_true", help="encrypt bundle using AES-256-GCM via SMX_BACKUP_KEY")
    verify_parser = subparsers.add_parser("verify-backup", help="verify a complete backup bundle (plain or encrypted)")
    verify_parser.add_argument("--input", required=True, type=Path, help="existing backup bundle")
    restore_parser = subparsers.add_parser("restore-bundle", help="verify and restore into a new isolated data directory")
    restore_parser.add_argument("--input", required=True, type=Path, help="existing backup bundle (plain or encrypted)")
    restore_parser.add_argument("--output", required=True, type=Path, help="new data directory (never overwritten)")
    pg_backup = subparsers.add_parser("backup-postgres", help="back up a PostgreSQL site, uploaded documents included, to one file")
    pg_backup.add_argument("--output", required=True, type=Path, help="new backup file (not overwritten)")
    pg_restore = subparsers.add_parser("restore-postgres", help="restore that file into a new, empty PostgreSQL database")
    pg_restore.add_argument("--input", required=True, type=Path, help="existing backup file")
    subparsers.add_parser("latency", help="read the app's log lines and print P50, P95 and P99 for each route")
    worker_parser = subparsers.add_parser("worker", help="run background job queue worker")
    worker_parser.add_argument("--once", action="store_true", help="drain queued jobs and exit")
    worker_parser.add_argument("--poll-interval", type=float, default=1.0, help="seconds to wait between queue checks")
    args = parser.parse_args()
    if args.command == "latency":
        from smarth_xerox.telemetry import latency_report
        print(f"{'Route':<64}{'Requests':>9}{'5xx':>6}{'P50 ms':>9}{'P95 ms':>9}{'P99 ms':>9}")
        for row in latency_report(sys.stdin):
            print(f"{row['route']:<64}{row['requests']:>9}{row['errors']:>6}{row['p50']:>9.0f}{row['p95']:>9.0f}{row['p99']:>9.0f}")
        return
    postgres = args.command in ("backup-postgres", "restore-postgres")
    if postgres and not config.DATABASE_URL:
        parser.error("Set SMX_DATABASE_URL to the PostgreSQL database first.")
    if postgres and ":6543/" in config.DATABASE_URL:
        parser.error("Port 6543 is Supabase's transaction pooler, which cannot make a backup. Use the session pooler address, port 5432.")
    if config.DATABASE_URL and not postgres and args.command not in ("setup", "create-super-admin", "worker"):
        parser.error("This command is for a local SQLite installation. Use backup-postgres and restore-postgres.")
    try:
        if args.command in ("setup", "create-super-admin"):
            _account_command(args.command)
        elif args.command == "reset-password":
            _offline_recovery(args.service_stopped)
        elif args.command == "backup-postgres":
            print(f"Backup written and read back: {args.output} ({backup_postgres(args.output) / 1024 ** 2:.1f} MB).")
        elif args.command == "restore-postgres":
            counts = restore_postgres(args.input)
            print(f"Restored {len(counts)} tables: " + ", ".join(f"{counts.get(name, 0)} {name}" for name in ("shops", "orders", "documents", "payments")) + ".")
        elif args.command == "backup":
            output = _safe_output(args.output)
            _backup_database(config.DATABASE, output)
            print(f"Database-only backup written to {output}. Private document bytes are not included.")
        elif args.command == "backup-bundle":
            manifest = backup_bundle(args.output, service_stopped=args.service_stopped, encrypt=args.encrypt)
            label = "Encrypted verified backup" if args.encrypt else "Verified complete backup"
            print(f"{label} written to {args.output} ({len(manifest['files'])} files).")
        elif args.command == "verify-backup":
            manifest = verify_bundle(args.input)
            print(f"Backup verified ({len(manifest['files'])} files, including the database).")
        elif args.command == "restore-bundle":
            manifest = restore_bundle(args.input, args.output)
            print(f"Restored and verified {len(manifest['files'])} files in the new directory {args.output}.")
            print("The live installation has not been changed. Follow docs/operations.md before switching data.")
        elif args.command == "worker":
            processed = _run_worker(once=args.once, poll_interval=args.poll_interval)
            if args.once:
                print(f"Worker drained {processed} job(s).")
    except sqlite3.IntegrityError as exc:
        raise SystemExit("Could not complete setup or maintenance: integrity constraint failed.") from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise SystemExit(f"Maintenance failed: {exc}") from exc


if __name__ == "__main__":
    main()
