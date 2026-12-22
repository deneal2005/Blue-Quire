from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

from . import config
from .db import atomic_operation, connect, now_iso

PDF_PAGE = re.compile(rb"/Type\s*/Page\b")
PDF_COUNT = re.compile(rb"/Type\s*/Pages\b.{0,300}?/Count\s+(\d+)\b", re.DOTALL)
SAFE_NAME = re.compile(r"[^A-Za-z0-9._() -]+")
SIGNATURES = {
    "pdf": lambda data: data[:1024].lstrip().startswith(b"%PDF-"),
    "jpg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
}


def safe_original_name(name: str) -> str:
    leaf = name.replace("\\", "/").split("/")[-1]
    cleaned = SAFE_NAME.sub("_", leaf).strip(" .")[:120]
    return cleaned or "document"


def _page_count(data: bytes, extension: str) -> int | None:
    if extension in ("jpg", "jpeg", "png"):
        return 1
    # Raw lexical PDF scanning is useful for local fixtures, but cannot
    # verify compressed object trees or exclude embedded spoofed page markers.
    # In production require a proper parser, or fall back to staff review.
    production = getattr(config, "ENV", "development").lower() == "production"
    parser = shutil.which("pdfinfo")
    if parser:
        with tempfile.TemporaryDirectory(prefix="copera-pdf-") as tmp:
            path = Path(tmp) / "document.pdf"
            path.write_bytes(data)
            try:
                # An untrusted parser must never inherit payment or server credentials.
                env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if key in os.environ}
                env.update({"HOME": tmp, "TMPDIR": tmp})
                with (Path(tmp) / "info.txt").open("w+b") as output:
                    result = subprocess.run([parser, str(path)], stdout=output, stderr=subprocess.DEVNULL,
                                            timeout=10, check=False, env=env)
                    output.seek(0)
                    info = output.read(65536)
                if result.returncode == 0:
                    if re.search(rb"^Encrypted:\s*yes\b", info, re.MULTILINE):
                        return None
                    match = re.search(rb"^Pages:\s+(\d{1,8})\s*$", info, re.MULTILINE)
                    if match and int(match.group(1)) > 0:
                        return int(match.group(1))
            except (OSError, subprocess.TimeoutExpired):
                pass
    if production:
        return None
    page_nodes = sum(1 for _ in PDF_PAGE.finditer(data))
    if page_nodes:
        return page_nodes
    counts = (int(m.group(1)) for m in PDF_COUNT.finditer(data) if len(m.group(1)) <= 8)
    return max(counts, default=0) or None


def _validate_image_dimensions(data: bytes, extension: str) -> None:
    """Read bounded headers without decompressing user-provided image data."""
    width = height = 0
    if extension == "png":
        if len(data) < 33 or data[8:16] != b"\x00\x00\x00\x0dIHDR":
            raise ValueError("The PNG image header is invalid.")
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        pos = 8
        while pos + 12 <= len(data):
            length, kind = int.from_bytes(data[pos:pos + 4], "big"), data[pos + 4:pos + 8]
            if pos + length + 12 > len(data):
                raise ValueError("The PNG contains an incomplete data segment.")
            if kind == b"acTL":
                raise ValueError("Animated PNG files are not supported for printing.")
            pos += length + 12
            if kind == b"IEND":
                break
    else:
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 0xFF:
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0xD9, 0xDA):
                break
            if marker in (0x01, *range(0xD0, 0xD8)):
                continue
            size = int.from_bytes(data[pos:pos + 2], "big")
            if size < 2 or pos + size > len(data):
                raise ValueError("The JPEG contains an invalid data segment.")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if size < 8:
                    raise ValueError("The JPEG image header is invalid.")
                height, width = int.from_bytes(data[pos + 3:pos + 5], "big"), int.from_bytes(data[pos + 5:pos + 7], "big")
                break
            pos += size
    if not (0 < width <= 16384 and 0 < height <= 16384 and width * height <= 64_000_000):
        raise ValueError("Image dimensions are invalid or exceed 64 megapixels. Resize the image and try again.")


def _convert_office(data: bytes, original_name: str, max_bytes: int) -> tuple[bytes, str]:
    if getattr(config, "ENV", "development").lower() == "production":
        raise ValueError("Office-file conversion is not enabled for production. Export a PDF and upload it instead.")
    converter = shutil.which("libreoffice") or shutil.which("soffice")
    if not converter:
        raise ValueError("DOC/DOCX conversion is unavailable on this server. Upload a PDF instead.")
    suffix = Path(original_name).suffix.lower()
    if suffix not in (".doc", ".docx"):
        raise ValueError("This document format is not supported.")
    if suffix == ".docx":
        try:
            import io
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if len(entries) > 2000 or sum(entry.file_size for entry in entries) > 100 * 1024 * 1024:
                    raise ValueError("The Office archive is larger than the supported expanded size.")
                names = {entry.filename for entry in entries}
                if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                    raise ValueError("The Office file is not a valid DOCX document.")
                if any(name.lower().endswith("vbaproject.bin") for name in names):
                    raise ValueError("Macro-enabled Office files are not supported. Export a PDF instead.")
        except (zipfile.BadZipFile, OSError) as error:
            raise ValueError("The Office file is not a valid DOCX document.") from error
    elif not data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise ValueError("The Office file is not a valid DOC document.")
    with tempfile.TemporaryDirectory(prefix="smx-convert-") as tmp:
        source = Path(tmp) / f"input{suffix}"
        source.write_bytes(data)
        profile = (Path(tmp) / "profile").as_uri()
        try:
            result = subprocess.run(
                [converter, f"-env:UserInstallation={profile}", "--headless", "--nologo",
                 "--nodefault", "--norestore", "--convert-to", "pdf", "--outdir", tmp, str(source)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError("Office conversion failed or timed out. Export a PDF and retry.") from error
        output = Path(tmp) / "input.pdf"
        if result.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
            raise ValueError("The office document could not be converted. Check the file and upload a PDF.")
        if output.stat().st_size > max_bytes:
            raise ValueError("The converted PDF exceeds the shop's upload limit.")
        return output.read_bytes(), "pdf"


def validate_document(data: bytes, original_name: str, settings: dict) -> tuple[bytes, str, str, int | None, bool]:
    name = safe_original_name(original_name)
    extension = Path(name).suffix.lower().lstrip(".")
    allowed = {str(item).lower().lstrip(".") for item in settings["general"].get("formats", [])}
    if extension not in allowed:
        raise ValueError(f"{extension.upper() or 'This'} format is not enabled by the shop.")
    if not data:
        raise ValueError("The selected file is empty.")
    if len(data) > min(settings["general"]["max_file_bytes"], 30 * 1024 ** 2):
        raise ValueError("This file is larger than the shop's upload limit.")
    if extension in ("doc", "docx"):
        data, extension = _convert_office(data, name, min(settings["general"]["max_file_bytes"], 30 * 1024 ** 2))
    signature = SIGNATURES.get(extension)
    if not signature or not signature(data):
        raise ValueError("The file contents do not match a supported document format.")
    if extension == "pdf" and b"%%EOF" not in data[-2048:]:
        raise ValueError("This PDF appears incomplete or corrupted. Export it again and retry.")
    if extension in ("jpg", "jpeg") and not data.endswith(b"\xff\xd9"):
        raise ValueError("This JPEG appears incomplete or corrupted. Export it again and retry.")
    if extension == "png" and b"IEND\xaeB`\x82" not in data[-20:]:
        raise ValueError("This PNG appears incomplete or corrupted. Export it again and retry.")
    if extension in ("jpg", "jpeg", "png"):
        _validate_image_dimensions(data, extension)
    mime = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}[extension]
    pages = _page_count(data, extension)
    max_pages = settings["general"].get("max_pages", 1000)
    if pages is not None and pages > max_pages:
        raise ValueError(f"This document exceeds the shop's {max_pages}-page limit.")
    needs_review = pages is None
    if pages is None and extension != "pdf":
        raise ValueError("The file page count could not be verified.")
    return data, mime, extension, pages, needs_review


def _shop_directory(shop_id: str) -> Path:
    if not isinstance(shop_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", shop_id):
        raise ValueError("Invalid storage destination.")
    root = config.STORAGE.resolve()
    directory = root / shop_id
    if directory.is_symlink() or directory.resolve().parent != root:
        raise ValueError("Invalid storage destination.")
    return directory


class DatabaseFile:
    """One private file kept in PostgreSQL, with the few Path methods the app uses."""

    def __init__(self, shop_id: str, name: str):
        self.shop_id, self.name = shop_id, name

    def _run(self, sql: str, *values):
        conn = connect()
        try:
            cursor = conn.execute(sql, (*values, self.shop_id, self.name))
            return cursor.fetchone() if cursor.description else None
        finally:
            conn.close()

    def is_file(self) -> bool:
        return self._run("SELECT 1 FROM document_files WHERE shop_id = ? AND name = ?") is not None

    exists = is_file

    def read_bytes(self) -> bytes:
        row = self._run("SELECT content FROM document_files WHERE shop_id = ? AND name = ?")
        if row is None:
            raise FileNotFoundError("Document not found.")
        return bytes(row[0])

    def write_bytes(self, data: bytes) -> None:
        self._run("INSERT INTO document_files(content, shop_id, name) VALUES (?, ?, ?) ON CONFLICT DO NOTHING", data)

    def unlink(self, missing_ok: bool = False) -> None:
        self._run("DELETE FROM document_files WHERE shop_id = ? AND name = ?")


@contextmanager
def on_disk(path):
    """A real file for the PDF tools, whichever place the document is kept in."""
    if not isinstance(path, DatabaseFile):
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="copera-file-") as tmp:
        target = Path(tmp) / path.name
        target.write_bytes(path.read_bytes())
        yield target


def store_document(shop_id: str, original_name: str, data: bytes) -> tuple[str, int]:
    suffix = Path(original_name).suffix.lower()
    if suffix in (".doc", ".docx"):
        suffix = ".pdf"
    if suffix not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ValueError("Invalid private document format.")
    opaque_name = f"{uuid.uuid4().hex}{suffix}"
    directory = _shop_directory(shop_id)
    if config.DATABASE_URL:
        DatabaseFile(shop_id, opaque_name).write_bytes(data)
        return opaque_name, len(data)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink():
        raise ValueError("Invalid storage destination.")
    target = directory / opaque_name
    temp = directory / f".{opaque_name}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    return opaque_name, len(data)


def document_path(shop_id: str, storage_name: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}\.(?:pdf|jpg|jpeg|png)", storage_name):
        raise ValueError("Invalid private document reference.")
    directory = _shop_directory(shop_id)
    if config.DATABASE_URL:
        stored = DatabaseFile(shop_id, storage_name)
        if not stored.is_file():
            raise FileNotFoundError("Document not found.")
        return stored
    path = directory / storage_name
    if path.is_symlink() or path.resolve().parent != directory or not path.is_file():
        raise FileNotFoundError("Document not found.")
    return path


@atomic_operation
def add_document(conn, shop_id: str, draft_id: str, original_name: str,
                 data: bytes, settings: dict) -> dict:
    draft = conn.execute(
        "SELECT d.token_hash FROM drafts d JOIN shops s ON s.id = d.shop_id "
        "WHERE d.id = ? AND d.shop_id = ? AND d.expires_at > ? AND s.status = 'active' "
        "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.shop_id = d.shop_id AND o.tracking_token_hash = d.token_hash)",
        (draft_id, shop_id, now_iso()),
    ).fetchone()
    if not draft:
        raise ValueError("This upload session expired or was already submitted. Start a new order.")
    count, total_bytes = conn.execute(
        "SELECT count(*), coalesce(sum(size_bytes), 0) FROM documents WHERE shop_id = ? AND draft_id = ? AND order_id IS NULL",
        (shop_id, draft_id),
    ).fetchone()
    if count >= settings["general"].get("max_files", 10):
        raise ValueError("This upload session has reached the shop's file limit.")
    converted, mime, extension, pages, needs_review = validate_document(data, original_name, settings)
    if total_bytes + len(converted) > getattr(config, "MAX_DRAFT_BYTES", 100 * 1024 * 1024):
        raise ValueError("The combined documents exceed the order upload limit.")
    used_bytes = conn.execute("SELECT coalesce(sum(size_bytes), 0) FROM documents WHERE shop_id = ? "
                              "AND storage_name NOT LIKE 'expired-%'", (shop_id,)).fetchone()[0]
    if used_bytes + len(converted) > getattr(config, "MAX_SHOP_STORAGE_BYTES", 2 * 1024 ** 3):
        raise ValueError("This shop has reached its private document storage limit. Contact the shop before uploading.")
    final_name = safe_original_name(original_name)
    if extension == "pdf" and Path(final_name).suffix.lower() in (".doc", ".docx"):
        final_name = f"{Path(final_name).stem}.pdf"
    storage_name, size = store_document(shop_id, final_name, converted)
    document_id = str(uuid.uuid4())
    defaults = {
        "color": "bw", "sides": "single", "paper_size": "A4", "copies": 1,
        "page_selection": "all", "add_ons": [], "orientation": "auto", "instructions": "", "pages_per_sheet": 1,
    }
    try:
        conn.execute(
            "INSERT INTO documents(id, shop_id, draft_id, original_name, storage_name, mime_type, "
            "size_bytes, page_count, needs_review, settings_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (document_id, shop_id, draft_id, final_name, storage_name, mime, size, pages,
             int(needs_review), json.dumps(defaults), now_iso()),
        )
    except Exception:
        document_path(shop_id, storage_name).unlink(missing_ok=True)
        raise
    return {
        "id": document_id, "original_name": final_name, "mime_type": mime,
        "size_bytes": size, "page_count": pages, "needs_review": needs_review, "settings": defaults,
        "_storage_name": storage_name,
    }
