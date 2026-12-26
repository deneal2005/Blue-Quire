from __future__ import annotations

import os
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Load simple KEY=value lines without overriding the process environment."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_dotenv()

def _secret_env(name: str, default: str = "") -> str:
    """Read an environment variable or its `<NAME>_FILE` secret-file counterpart."""
    value = os.getenv(name, "").strip()
    if value:
        return value
    file_path = os.getenv(f"{name}_FILE", "").strip()
    if file_path:
        path = Path(file_path)
        if not path.is_file():
            raise ValueError(f"{name}_FILE does not point to a readable file.")
        return path.read_text(encoding="utf-8").strip()
    return default


# Vercel runs copies of the container on demand: no lasting disk, HTTPS in front,
# and it chooses the port. "trial" keeps every production safeguard but serves
# the draft policy page, marks the site as a trial and never takes online payments.
VERCEL = any(name == "VERCEL" or name.startswith("VERCEL_") for name in os.environ)
HOST = "0.0.0.0" if VERCEL else os.getenv("SMX_HOST", "127.0.0.1")
PORT = int((os.getenv("PORT") if VERCEL else "") or os.getenv("SMX_PORT", "8080"))
ENV = os.getenv("SMX_ENV") or ("trial" if VERCEL else "development")
DATABASE_URL = _secret_env("SMX_DATABASE_URL")
REDIS_URL = _secret_env("SMX_REDIS_URL")
REDIS_TIMEOUT_SECONDS = float(os.getenv("SMX_REDIS_TIMEOUT_SECONDS", "1.5"))
DB_POOL_MAX = int(os.getenv("SMX_DB_POOL_MAX", "32"))
DB_POOL_IDLE = int(os.getenv("SMX_DB_POOL_IDLE", "12"))
DB_STATEMENT_TIMEOUT_MS = int(os.getenv("SMX_DB_STATEMENT_TIMEOUT_MS", "15000"))
DATABASE = Path(os.getenv("SMX_DATABASE", "data/xerox.sqlite3"))
if not DATABASE.is_absolute():
    DATABASE = ROOT / DATABASE
STORAGE = Path(os.getenv("SMX_STORAGE", "data/private-documents"))
if not STORAGE.is_absolute():
    STORAGE = ROOT / STORAGE
MAX_REQUEST_BYTES = int(os.getenv("SMX_MAX_REQUEST_BYTES", str(32 * 1024 * 1024)))
_VERCEL_HOST = os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "") if VERCEL else ""
PUBLIC_BASE_URL = (os.getenv("SMX_PUBLIC_BASE_URL")
                   or (f"https://{_VERCEL_HOST}" if _VERCEL_HOST else f"http://127.0.0.1:{PORT}")).rstrip("/")
CDN_BASE_URL = os.getenv("SMX_CDN_BASE_URL", "").strip().rstrip("/")
SECURE_COOKIES = os.getenv("SMX_SECURE_COOKIES", "true" if VERCEL else "false").lower() == "true"
SESSION_IDLE_MINUTES = int(os.getenv("SMX_SESSION_IDLE_MINUTES", "240"))
# Vercel refuses larger requests and responses, so big files travel in pieces.
TRANSFER_CHUNK_BYTES = 4_000_000
# Forwarded client IPs are ignored unless the immediate peer is explicitly trusted.
TRUSTED_PROXY_CIDRS = os.getenv("SMX_TRUSTED_PROXY_CIDRS", "")
# File checks and print layouts use much memory, so only a few run at once. Others wait a moment.
UPLOAD_WORKERS = int(os.getenv("SMX_UPLOAD_WORKERS", "6" if VERCEL else "4"))
LAYOUT_WORKERS = int(os.getenv("SMX_LAYOUT_WORKERS", "2"))
MAX_HTTP_WORKERS = int(os.getenv("SMX_MAX_HTTP_WORKERS", "64"))
REQUEST_TIMEOUT_SECONDS = int(os.getenv("SMX_REQUEST_TIMEOUT_SECONDS", "20"))
MAX_ACTIVE_DRAFTS_PER_SHOP = int(os.getenv("SMX_MAX_ACTIVE_DRAFTS_PER_SHOP", "200"))
MAX_SHOP_STORAGE_BYTES = int(os.getenv("SMX_MAX_SHOP_STORAGE_BYTES", str(150 * 1024 ** 2 if DATABASE_URL else 2 * 1024 ** 3)))
MAX_DRAFT_BYTES = int(os.getenv("SMX_MAX_DRAFT_BYTES", str(100 * 1024 ** 2)))
ABANDONED_ORDER_DAYS = int(os.getenv("SMX_ABANDONED_ORDER_DAYS", "30"))
RAZORPAY_KEY_ID = _secret_env("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = _secret_env("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = _secret_env("RAZORPAY_WEBHOOK_SECRET")
RAZORPAY_MERCHANT_SHOP_SLUG = os.getenv("SMX_RAZORPAY_MERCHANT_SHOP_SLUG", "").strip()
RAZORPAY_MERCHANT_APPROVED = os.getenv("SMX_RAZORPAY_MERCHANT_APPROVED", "false").lower() == "true"
LOG_FORMAT = os.getenv("SMX_LOG_FORMAT", "json").strip().lower()
METRICS_TOKEN = _secret_env("SMX_METRICS_TOKEN")
ALERT_WEBHOOK_URL = _secret_env("SMX_ALERT_WEBHOOK_URL")
OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
OTEL_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "blue-quire").strip() or "blue-quire"
BACKUP_KEY = _secret_env("SMX_BACKUP_KEY")
INLINE_WORKER = os.getenv("SMX_INLINE_WORKER", "true").lower() == "true"
ALLOW_LOCAL_PRINTER_SCAN = os.getenv(
    "SMX_LOCAL_PRINTER_SCAN",
    "true" if ENV != "production" and not VERCEL else "false",
).lower() == "true"


def origin_tuple(value: str) -> tuple[str, str, int] | None:
    """Canonical, exact HTTP origin: scheme, DNS/IP host and effective port."""
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            return None
        if not value.isascii() or any(char.isspace() for char in value):
            return None
        # Backslashes and delimiters confuse URL parsers; reject rather than normalize.
        if any(char in parsed.netloc for char in ("\\", "%", ",", "@")):
            return None
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            return None
        return parsed.scheme, parsed.hostname.lower(), port
    except (ValueError, TypeError, AttributeError):
        return None


def trusted_proxy_networks() -> tuple:
    networks = []
    for item in TRUSTED_PROXY_CIDRS.split(","):
        item = item.strip()
        if not item:
            continue
        network = ipaddress.ip_network(item, strict=False)
        if network.prefixlen == 0:
            raise ValueError("SMX_TRUSTED_PROXY_CIDRS cannot trust the entire internet.")
        networks.append(network)
    return tuple(networks)


def is_public() -> bool:
    """A site on the internet, where every safeguard applies."""
    return ENV.lower() in ("production", "trial")


def online_checkout_allowed(shop_slug: str) -> bool:
    if ENV.lower() == "trial" or not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
        return False
    if ENV.lower() != "production":
        return True
    return bool(RAZORPAY_WEBHOOK_SECRET and RAZORPAY_MERCHANT_APPROVED and
                RAZORPAY_MERCHANT_SHOP_SLUG and shop_slug == RAZORPAY_MERCHANT_SHOP_SLUG)


def validate_runtime() -> None:
    """Fail closed for an explicitly designated production installation."""
    if ENV.lower() not in ("development", "production", "test", "trial"):
        raise ValueError("SMX_ENV must be development, test, trial, or production.")
    if VERCEL and not DATABASE_URL:
        raise ValueError("SMX_DATABASE_URL is required on Vercel, because files on its disk are lost.")
    if not 1 <= PORT <= 65535:
        raise ValueError("SMX_PORT must be between 1 and 65535.")
    if not 1 <= MAX_HTTP_WORKERS <= 128:
        raise ValueError("SMX_MAX_HTTP_WORKERS must be in 1–128.")
    if not 1 <= UPLOAD_WORKERS <= 32 or not 1 <= LAYOUT_WORKERS <= 32:
        raise ValueError("SMX_UPLOAD_WORKERS and SMX_LAYOUT_WORKERS must be in 1–32.")
    if not 5 <= REQUEST_TIMEOUT_SECONDS <= 120:
        raise ValueError("SMX_REQUEST_TIMEOUT_SECONDS must be in 5–120.")
    if not 1 <= DB_POOL_MAX <= 256 or not 1 <= DB_POOL_IDLE <= DB_POOL_MAX:
        raise ValueError("SMX_DB_POOL_MAX and SMX_DB_POOL_IDLE must be positive with idle <= max.")
    if not 1000 <= DB_STATEMENT_TIMEOUT_MS <= 120000:
        raise ValueError("SMX_DB_STATEMENT_TIMEOUT_MS must be in 1000–120000.")
    if not 5 <= SESSION_IDLE_MINUTES <= 720:
        raise ValueError("SMX_SESSION_IDLE_MINUTES must be in 5–720.")
    if not 1024 <= MAX_REQUEST_BYTES <= 128 * 1024 ** 2:
        raise ValueError("SMX_MAX_REQUEST_BYTES must be between 1 KB and 128 MB.")
    if (not 1 <= MAX_ACTIVE_DRAFTS_PER_SHOP <= 10000 or MAX_SHOP_STORAGE_BYTES < MAX_REQUEST_BYTES
            or not MAX_REQUEST_BYTES <= MAX_DRAFT_BYTES <= MAX_SHOP_STORAGE_BYTES):
        raise ValueError("Draft and shop storage limits must be positive and storage must accommodate one request.")
    if not 1 <= ABANDONED_ORDER_DAYS <= 365:
        raise ValueError("SMX_ABANDONED_ORDER_DAYS must be in 1–365.")
    trusted_proxy_networks()
    origin = origin_tuple(PUBLIC_BASE_URL)
    if origin is None:
        raise ValueError("SMX_PUBLIC_BASE_URL must be an HTTP(S) origin without credentials, query, or path.")
    if CDN_BASE_URL and origin_tuple(CDN_BASE_URL) is None:
        raise ValueError("SMX_CDN_BASE_URL must be an HTTP(S) origin without credentials, query, or path.")
    if is_public():
        import importlib.util
        import shutil
        if not all(shutil.which(tool) for tool in ("pdfinfo", "pdftoppm", "gs")) or not all(
            importlib.util.find_spec(module) for module in ("pypdf", "PIL", "argon2", "brotli")
        ):
            raise ValueError("Production prerequisites are missing. Install requirements.txt, Poppler and Ghostscript.")
        if origin[0] != "https" or not SECURE_COOKIES:
            raise ValueError("Production requires an HTTPS SMX_PUBLIC_BASE_URL and SMX_SECURE_COOKIES=true.")
        gateway = (RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, RAZORPAY_WEBHOOK_SECRET)
        if any(gateway) and not all(gateway):
            raise ValueError("Production Razorpay configuration requires all three credentials, or none.")
        if all(gateway) and (not RAZORPAY_MERCHANT_APPROVED
                             or len(RAZORPAY_MERCHANT_SHOP_SLUG) > 60
                             or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", RAZORPAY_MERCHANT_SHOP_SLUG)):
            raise ValueError(
                "Production Razorpay requires one explicitly approved merchant shop slug. "
                "Confirm the payee and gateway contract before setting SMX_RAZORPAY_MERCHANT_APPROVED=true."
            )
