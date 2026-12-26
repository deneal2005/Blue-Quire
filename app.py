#!/usr/bin/env python3
from __future__ import annotations

import gzip
import hashlib
import ipaddress
import logging
import re
import signal
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from smarth_xerox import assets, config
from smarth_xerox.cache import CACHE
from smarth_xerox.db import close_pools
from smarth_xerox.http_app import Application, Response, json_response
from smarth_xerox.jobs import acquire_leader_lock, worker_loop
from smarth_xerox.observability import METRICS, configure_logging
from smarth_xerox.retention import cleanup_expired
from smarth_xerox.telemetry import route_name

UPLOAD_PATH = re.compile(r"/api/public/shops/[A-Za-z0-9-]+/documents(?:/parts|/[a-f0-9-]{36}/replace)?/?")
UPLOAD_SLOTS = threading.BoundedSemaphore(config.UPLOAD_WORKERS)
UPLOAD_WAIT_SECONDS = 5
application: Application | None = None
LOGGER = logging.getLogger("copera.http")


def _ip(value):
    address = ipaddress.ip_address(value)
    return getattr(address, "ipv4_mapped", None) or address


def request_client_ip(peer: str, headers) -> str:
    """Trust only explicitly configured proxy peers; walk the chain right to left."""
    try:
        if config.VERCEL:
            # Vercel sets this itself and replaces any value a visitor sends.
            return str(_ip(headers.get("X-Vercel-Forwarded-For", "").split(",")[0].strip()))
        current = _ip(peer)
        networks = config.trusted_proxy_networks()
        def trusted(address):
            return any(address.version == net.version and address in net for net in networks)
        if not trusted(current):
            return str(current)
        fields = headers.get_all("X-Forwarded-For", []) if hasattr(headers, "get_all") else [headers.get("X-Forwarded-For", "")]
        if len(fields) != 1 or len(fields[0]) > 1024:
            return str(current)
        forwarded = fields[0].split(",")
        if len(forwarded) > 16:
            return str(current)
        addresses = [_ip(part.strip()) for part in forwarded]
        for address in reversed(addresses):
            if not trusted(current):
                break
            current = address
        return str(current)
    except (ValueError, TypeError):
        return peer


class BoundedHTTPServer(ThreadingHTTPServer):
    """Reject excess connections before allocating an unbounded handler thread."""
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True
    request_queue_size = 256

    def __init__(self, server_address, handler_class):
        self._workers = threading.BoundedSemaphore(config.MAX_HTTP_WORKERS)
        super().__init__(server_address, handler_class)

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            body = b'{"error":{"code":"service_busy","message":"The service is temporarily busy. Please retry."}}'
            try:
                request.settimeout(2)
                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Cache-Control: no-store\r\nRetry-After: 3\r\nConnection: close\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            try:
                request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            super().process_request(request, client_address)
        except BaseException:
            self._workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()


def _negotiate_encoding(headers) -> str:
    raw = headers.get("Accept-Encoding", "") if headers else ""
    if not isinstance(raw, str) or not raw:
        return ""
    tokens = {part.split(";", 1)[0].strip().lower() for part in raw.split(",")}
    if "br" in tokens:
        return "br"
    if "gzip" in tokens:
        return "gzip"
    return ""


def _csp_header() -> str:
    cdn = ""
    raw_cdn = getattr(config, "CDN_BASE_URL", "").strip().rstrip("/")
    if raw_cdn:
        parsed = urlsplit(raw_cdn)
        if parsed.scheme in ("https", "http") and parsed.netloc:
            cdn = f" {parsed.scheme}://{parsed.netloc}"
    return (
        f"default-src 'self'; img-src 'self'{cdn} data: blob:; style-src 'self'{cdn}; "
        f"script-src 'self'{cdn} https://checkout.razorpay.com; connect-src 'self' https://api.razorpay.com; "
        "frame-src blob: https://api.razorpay.com https://checkout.razorpay.com; object-src 'none'; "
        "base-uri 'self'; frame-ancestors 'none'; form-action 'self' https://api.razorpay.com"
    )


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "BlueQuire"
    sys_version = ""
    # The bundled server closes each connection; use a robust reverse proxy at
    # the network perimeter for TLS, request deadlines and connection buffering.
    protocol_version = "HTTP/1.0"

    def setup(self) -> None:
        self.request.settimeout(config.REQUEST_TIMEOUT_SECONDS)
        self.request_id = uuid.uuid4().hex
        self.began = time.perf_counter()
        super().setup()

    def log_request(self, code="-", size="-") -> None:
        # Never log a raw target, query, cookie, bearer credential, or customer IP.
        method = self.command if self.command in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE") else "OTHER"
        try:
            route = route_name(urlsplit(self.path).path)
        except (ValueError, AttributeError):
            route = "other"
        LOGGER.info("request", extra={"fields": {
            "request_id": self.request_id, "method": method, "route": route, "status": int(code),
            "duration_ms": round((time.perf_counter() - self.began) * 1000, 1)}})

    def log_message(self, format_string: str, *args) -> None:
        # BaseHTTPRequestHandler may pass an untrusted request line in error messages.
        LOGGER.debug("request_id=%s HTTP protocol event", self.request_id)

    def send_error(self, code, message=None, explain=None) -> None:
        self.close_connection = True
        self._send(json_response(code, {"error": {"code": "http_error",
                                                 "message": "The HTTP request could not be accepted."}}))

    def _body_length(self, method: str, path: str) -> int:
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding", []):
            raise RequestRejected(400, "transfer_encoding", "Transfer-Encoding is not supported; send one Content-Length header.")
        if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
            raise RequestRejected(400, "invalid_length", "Request length is invalid.")
        size = int(lengths[0]) if lengths else 0
        if method in ("GET", "HEAD") and size:
            raise RequestRejected(400, "unexpected_body", "This request method does not accept a body.")
        limit = config.MAX_REQUEST_BYTES
        upload = method == "POST" and bool(UPLOAD_PATH.fullmatch(path))
        if upload and path.rstrip("/").endswith("/parts"):
            limit = config.TRANSFER_CHUNK_BYTES
        elif upload:
            limit = min(limit, 32 * 1024 ** 2)
        else:
            limit = min(limit, 1024 * 1024)
        if path in ("/api/auth/login", "/api/agent/pair"):
            limit = min(limit, 16 * 1024)
        if size > limit:
            raise RequestRejected(413, "request_too_large", "Request is larger than the server limit.")
        if size and not upload:
            media_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if media_type != "application/json" and not media_type.endswith("+json"):
                raise RequestRejected(415, "unsupported_media_type", "Send a JSON request body.")
        return size

    def _validate_target(self) -> str:
        try:
            parsed = urlsplit(self.path)
            if (not self.path.startswith("/") or parsed.scheme or parsed.netloc
                    or parsed.fragment or len(self.path) > 8192):
                raise ValueError
            path = parsed.path
        except (ValueError, AttributeError):
            raise RequestRejected(400, "invalid_target", "The request target is invalid.") from None
        for name in ("Origin", "Sec-Fetch-Site", "Cookie", "Authorization", "X-CSRF-Token", "X-Shop-Slug",
                     "X-Order-Draft", "X-Tracking-Token", "Idempotency-Key", "Content-Type",
                     "X-Razorpay-Signature", "X-Razorpay-Event-Id"):
            values = self.headers.get_all(name, [])
            if len(values) > 1 or any("\r" in value or "\n" in value for value in values):
                raise RequestRejected(400, "invalid_header", "The request contains an invalid or repeated header.")
        hosts = self.headers.get_all("Host", [])
        if len(hosts) > 1 or (hosts and (not hosts[0] or any(c in hosts[0] for c in "/?#\\"))):
            raise RequestRejected(400, "invalid_host", "The request Host header is invalid.")
        host_origin = config.origin_tuple("https://" + hosts[0]) if hosts else None
        if hosts and host_origin is None:
            raise RequestRejected(400, "invalid_host", "The request Host header is invalid.")
        # Plain loopback health checks remain usable in production. All user-facing
        # routes use the public canonical host, even when incoming TLS terminates at a proxy.
        health = path in ("/api/health", "/api/live", "/api/health/live", "/api/health/ready") and self.command in ("GET", "HEAD")
        if config.is_public() and not health:
            if host_origin != config.origin_tuple(config.PUBLIC_BASE_URL):
                if config.VERCEL and self.command in ("GET", "HEAD") and path in assets.ROUTES:
                    # Vercel gives every deployment its own address. Send its visitors to the real
                    # site. The target host is always ours, never taken from the request.
                    raise RequestRejected(307, "moved", "Blue Quire is at its public address.",
                                          {"Location": config.PUBLIC_BASE_URL + self.path})
                raise RequestRejected(421, "invalid_host", "Use the configured public Blue Quire address.")
        return path

    def _serve(self, method: str) -> None:
        started = time.perf_counter()
        route = getattr(self, "path", "/")
        try:
            route = self._validate_target()
            length = self._body_length(method, route)
            if route == "/api/live" and method in ("GET", "HEAD"):
                # The process answers. /api/health also asks the database.
                response = json_response(200, {"status": "ok"})
            elif route in assets.ROUTES and method in ("GET", "HEAD"):
                content, content_type, headers = assets.load(route, urlsplit(self.path).query)
                if headers["ETag"] in self.headers.get("If-None-Match", ""):
                    response = Response(304, b"", content_type, headers)
                else:
                    encoding = {}
                    if method != "HEAD":
                        content, encoding = assets.compress(content, content_type, self.headers.get("Accept-Encoding", ""))
                    response = Response(200, content, content_type, {**headers, **encoding})
            elif method == "HEAD" and route not in ("/api/health", "/api/live", "/api/health/live", "/api/health/ready"):
                # Do not turn a HEAD into a potentially state-changing agent GET.
                response = json_response(405, {"error": {"code": "method_not_allowed", "message": "HEAD is not supported for this route."}})
            else:
                response = self._dispatch("GET" if method == "HEAD" else method, length)
                # Sign-in answers carry secrets, whose length compression could reveal.
                if (response.status == 200 and method != "HEAD" and not route.startswith("/api/auth/")
                        and "Content-Range" not in response.headers and "Content-Encoding" not in response.headers):
                    response.body, encoding = assets.compress(response.body, response.content_type,
                                                              self.headers.get("Accept-Encoding", ""), fast=True)
                    response.headers = {**response.headers, **encoding}
        except RequestRejected as error:
            self.close_connection = True
            response = json_response(error.status, {"error": {"code": error.code, "message": error.message}}, error.headers)
        except OSError:
            self.close_connection = True
            response = json_response(503, {"error": {"code": "service_unavailable", "message": "The service is temporarily unavailable."}})
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        METRICS.observe_request(method, route_name(route), response.status, elapsed_ms)
        self._send(response)

    def do_HEAD(self) -> None:
        self._serve("HEAD")

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_PATCH(self) -> None:
        self._serve("PATCH")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def _dispatch(self, method: str, length: int):
        upload = method == "POST" and bool(UPLOAD_PATH.fullmatch(urlsplit(self.path).path))
        if upload and not UPLOAD_SLOTS.acquire(timeout=UPLOAD_WAIT_SECONDS):
            self.close_connection = True
            return json_response(503, {"error": {"code": "upload_busy", "message": "The shop is checking other files. Try again shortly."}}, {"Retry-After": "3"})
        try:
            return self._dispatch_body(method, length)
        finally:
            if upload:
                UPLOAD_SLOTS.release()

    def _dispatch_body(self, method: str, length: int):
        try:
            body = self.rfile.read(length) if length else b""
        except (socket.timeout, TimeoutError, OSError):
            self.close_connection = True
            return json_response(408, {"error": {"code": "request_timeout", "message": "The request body could not be received in time."}})
        if len(body) != length:
            self.close_connection = True
            return json_response(400, {"error": {"code": "incomplete_body", "message": "The request body is incomplete."}})
        if application is None:
            return json_response(503, {"error": {"code": "not_ready", "message": "The application is starting."}})
        if not self.headers.get("X-Request-Id"):
            self.headers["X-Request-Id"] = self.request_id
        return application.handle(method, self.path, self.headers, body, request_client_ip(self.client_address[0], self.headers))

    def _send(self, response) -> None:
        try:
            body = response.body
            headers = dict(response.headers)
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            if response.status != 304:
                self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header("Content-Security-Policy", _csp_header())
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
            self.send_header("X-Request-ID", headers.get("X-Request-Id", self.request_id))
            self.send_header("Cache-Control", headers.get("Cache-Control", "no-store"))
            if config.ENV.lower() == "trial":
                self.send_header("X-Robots-Tag", "noindex")
            if config.SECURE_COOKIES:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for key, value in headers.items():
                if key.lower() in ("cache-control", "cross-origin-resource-policy", "content-length", "content-type", "x-request-id"):
                    continue
                if isinstance(value, list):
                    for item in value:
                        self.send_header(key, item)
                else:
                    self.send_header(key, value)
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            if self.command != "HEAD" and response.status != 304:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            LOGGER.debug("request_id=%s connection ended before response", self.request_id)


class RequestRejected(Exception):
    def __init__(self, status, code, message, headers=None):
        super().__init__(code)
        self.status, self.code, self.message, self.headers = status, code, message, headers


def main() -> None:
    global application
    configure_logging()
    config.validate_runtime()
    from smarth_xerox.legal import validate_legal_launch
    validate_legal_launch()
    application = Application()
    if not config.VERCEL and acquire_leader_lock("retention_cleanup_boot", ttl_seconds=300):
        cleanup_expired()
    stop_cleanup = threading.Event()
    stop_worker = threading.Event()

    def cleanup_loop() -> None:
        while not stop_cleanup.wait(24 * 60 * 60):
            try:
                if acquire_leader_lock("retention_cleanup_daily", ttl_seconds=3600):
                    cleanup_expired()
            except Exception as error:
                logging.getLogger("copera.retention").error("Scheduled cleanup failed (%s)", type(error).__name__)

    threading.Thread(target=cleanup_loop, daemon=True, name="copera-retention").start()
    worker_thread = None
    if getattr(config, "INLINE_WORKER", True):
        worker_thread = threading.Thread(
            target=worker_loop, args=(stop_worker,), daemon=True, name="bluequire-worker"
        )
        worker_thread.start()
    server = BoundedHTTPServer((config.HOST, config.PORT), RequestHandler)
    stopping = threading.Event()

    def stop_server(signum, _frame):
        if not stopping.is_set():
            stopping.set()
            if application is not None:
                application.is_draining = True
            stop_cleanup.set()
            stop_worker.set()
            LOGGER.info("Graceful shutdown requested (signal=%s)", signum)
            # Calling shutdown from the serve_forever thread would deadlock.
            threading.Thread(target=server.shutdown, daemon=True, name="copera-shutdown").start()

    signal.signal(signal.SIGINT, stop_server)
    signal.signal(signal.SIGTERM, stop_server)
    print(f"Blue Quire listening on http://{config.HOST}:{config.PORT}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop_cleanup.set()
        stop_worker.set()
        if worker_thread is not None:
            worker_thread.join(timeout=5.0)
        server.server_close()
        close_pools()
        CACHE.close()


if __name__ == "__main__":
    main()
