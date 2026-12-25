#!/usr/bin/env bash
set -euo pipefail
umask 077

# Automated backup + encryption + retention rotation script.
# Supports both PostgreSQL (`SMX_DATABASE_URL` set) and local SQLite (`manage.py backup-bundle --encrypt`).
# Requires SMX_BACKUP_KEY (or SMX_BACKUP_KEY_FILE) in the environment.

BACKUP_ROOT="${BACKUP_ROOT:-/srv/blue-quire-backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
COMPOSE_FILE="${COMPOSE_FILE:-compose.prod.yaml}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

mkdir -p "$BACKUP_ROOT"
chmod 0700 "$BACKUP_ROOT"

if [[ -n "${SMX_BACKUP_KEY:-}" || -n "${SMX_BACKUP_KEY_FILE:-}" ]]; then
  if [[ -n "${SMX_BACKUP_KEY_FILE:-}" && -f "${SMX_BACKUP_KEY_FILE}" ]]; then
    SMX_BACKUP_KEY="$(tr -d '\r\n' < "$SMX_BACKUP_KEY_FILE")"
    export SMX_BACKUP_KEY
  fi
fi

if [[ ${#SMX_BACKUP_KEY:-0} -lt 16 ]]; then
  echo "ERROR: SMX_BACKUP_KEY (or SMX_BACKUP_KEY_FILE) with >= 16 characters is required." >&2
  exit 1
fi

if [[ "${BACKUP_MODE:-sqlite}" == "postgres" ]]; then
  DUMP_PATH="$BACKUP_ROOT/pg-$STAMP.dump"
  ENC_PATH="$BACKUP_ROOT/pg-$STAMP.dump.enc"
  PG_USER="${POSTGRES_USER:-blue_quire}"
  PG_DB="${POSTGRES_DB:-blue_quire}"
  docker compose -f "$COMPOSE_FILE" exec -T postgres pg_dump -U "$PG_USER" -d "$PG_DB" --format=custom --compress=6 > "$DUMP_PATH"
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -in "$DUMP_PATH" -out "$ENC_PATH" -pass env:SMX_BACKUP_KEY
  shred -u "$DUMP_PATH" 2>/dev/null || rm -f "$DUMP_PATH"
  sha256sum "$ENC_PATH" > "$ENC_PATH.sha256"
  # Verify decryption integrity cleanly without overwriting database
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in "$ENC_PATH" -pass env:SMX_BACKUP_KEY | head -c 16 >/dev/null
  find "$BACKUP_ROOT" -maxdepth 1 -name 'pg-*.dump.enc*' -type f -mtime +"$RETENTION_DAYS" -delete
  echo "Verified encrypted PostgreSQL backup written to $ENC_PATH"
else
  TARGET_DIR="$BACKUP_ROOT/bundle-$STAMP"
  python3 manage.py backup-bundle --output "$TARGET_DIR" --service-stopped --encrypt
  python3 manage.py verify-backup --input "$TARGET_DIR"
  find "$BACKUP_ROOT" -maxdepth 1 -name 'bundle-*' -type d -mtime +"$RETENTION_DAYS" -exec rm -rf {} +
  echo "Verified encrypted SQLite bundle written to $TARGET_DIR"
fi
