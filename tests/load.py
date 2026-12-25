"""Load test against a throwaway copy of the app on this computer. Never a live site.

    python tests/load.py [--orders 20000] [--users 16] [--seconds 5]

It fills a temporary shop with past orders, starts app.py, sends requests from many
customers at once and prints response times. It uses SQLite, or a new schema in the
local PostgreSQL that SMX_TEST_POSTGRES names.
"""
import argparse
import http.client
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT, EMAIL, PASSWORD = 18200 + os.getpid() % 700, "owner@example.test", "load-test-passphrase-1"
BASE = "/api/public/shops/load"


def seed(orders):
    from smarth_xerox import accounts, db
    db.migrate()
    with db.connect() as conn:
        shop, owner = accounts.setup_shop(conn, "Load Test Shop", "load", EMAIL, PASSWORD)
        prices = {**accounts.DEFAULT_SETTINGS["pricing"], "rates": {"A4": {
            "bw_simplex_per_side": 200, "bw_duplex_per_sheet": 300, "color_simplex_per_side": 1000, "color_duplex_per_sheet": 1500}}}
        accounts.save_setting(conn, shop, "pricing", prices, owner, tuple(accounts.DEFAULT_SETTINGS))
        conn.execute("BEGIN IMMEDIATE")
        # Room for the whole test, so that plan limits do not end it.
        conn.execute("UPDATE plans SET monthly_orders = 1000000, monthly_pages = 100000000")
        now = datetime.now(timezone.utc)
        for n in range(orders):
            at = (now - timedelta(minutes=9 * n + 60)).isoformat(timespec="seconds")
            order, document, pages = f"o{n}", f"d{n}", n % 40 + 1
            layout = json.dumps({"copies": n % 3 + 1, "color": "bw", "sides": ("single", "double")[n % 2], "paper_size": "A4",
                                 "page_selection": "all", "orientation": "auto", "pages_per_sheet": (1, 2, 4)[n % 3], "add_ons": []})
            conn.execute("INSERT INTO orders(id, shop_id, ticket, tracking_token_hash, customer_name, status, payment_status, payment_method, "
                         "subtotal_paise, tax_paise, total_paise, pricing_snapshot_json, idempotency_key, request_hash, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, 'completed', 'paid', 'counter', 200, 0, 200, '{}', ?, 'x', ?, ?)",
                         (order, shop, f"PAST-{n:06}", order, f"Customer {n}", order, at, at))
            conn.execute("INSERT INTO documents(id, shop_id, order_id, original_name, storage_name, mime_type, size_bytes, page_count, settings_json, created_at) "
                         "VALUES (?, ?, ?, ?, ?, 'application/pdf', 100, ?, ?, ?)", (document, shop, order, f"notes-{n}.pdf", f"expired-{n}", pages, layout, at))
            conn.execute("INSERT INTO payments(id, shop_id, order_id, provider, method, amount_paise, status, idempotency_key, created_at, updated_at, paid_at) "
                         "VALUES (?, ?, ?, 'counter', 'cash', 200, 'paid', ?, ?, ?, ?)", (f"p{n}", shop, order, f"p{n}", at, at, at))
            conn.execute("INSERT INTO print_jobs(id, shop_id, order_id, document_id, method, status, dedupe_key, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, 'manual', 'completed', ?, ?, ?)", (f"j{n}", shop, order, document, f"j{n}", at, at))
        conn.commit()


def call(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    try:
        # Every request is a different visitor, so per-visitor limits do not hide the server's speed.
        visitor = "10." + ".".join(str(byte) for byte in secrets.token_bytes(3))
        conn.request(method, path, body, {"X-Forwarded-For": visitor, "Accept-Encoding": "br, gzip", **(headers or {})})
        reply = conn.getresponse()
        return reply.status, reply.read(), reply.headers
    finally:
        conn.close()


def sample_pdf(pages=4):
    from PIL import Image
    images = [Image.effect_noise((620, 877), 60).convert("RGB") for _ in range(pages)]
    data = io.BytesIO()
    images[0].save(data, "PDF", save_all=True, append_images=images[1:])
    return data.getvalue()


def expect(result, *wanted):
    if result[0] not in wanted:
        raise RuntimeError(f"HTTP {result[0]} {result[1][:80]!r}")
    return result


def upload(pdf):
    _, body, _ = expect(call("POST", BASE + "/drafts", b"{}", {"Content-Type": "application/json", "Idempotency-Key": secrets.token_hex(16)}), 201)
    headers = {"X-Order-Draft": json.loads(body)["token"]}
    form = b'--b\r\nContent-Disposition: form-data; name="files"; filename="a.pdf"\r\nContent-Type: application/pdf\r\n\r\n' + pdf + b"\r\n--b--\r\n"
    while True:  # The app checks two files at a time and asks the others to try again.
        result = call("POST", BASE + "/documents", form, {**headers, "Content-Type": "multipart/form-data; boundary=b"})
        if result[0] != 503:
            break
        time.sleep(0.2)
    return headers, json.loads(expect(result, 201)[1])["documents"][0]["id"]


def order(pdf):
    headers, _ = upload(pdf)
    expect(call("POST", BASE + "/quote", b"{}", {**headers, "Content-Type": "application/json"}), 200)
    expect(call("POST", BASE + "/orders", b'{"payment_method":"counter"}',
                {**headers, "Content-Type": "application/json", "Idempotency-Key": secrets.token_hex(16)}), 201)


def measure(name, users, seconds, action):
    times, errors, lock, stop = [], {}, threading.Lock(), time.perf_counter() + seconds

    def user(number):
        while time.perf_counter() < stop:
            began = time.perf_counter()
            try:
                action(number)
                problem = None
            except Exception as error:
                problem = str(error)[:90]
            with lock:
                if problem:
                    errors[problem] = errors.get(problem, 0) + 1
                else:
                    times.append(time.perf_counter() - began)

    began = time.perf_counter()
    threads = [threading.Thread(target=user, args=(n,)) for n in range(users)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    spent = time.perf_counter() - began
    times.sort()
    at = lambda share: f"{times[min(len(times) - 1, int(len(times) * share))] * 1000:8.0f}" if times else "       -"
    print(f"{name:<24}{users:>5}{len(times) / spent:>9.1f}{at(.5)}{at(.95)}{at(.99)}{sum(errors.values()):>8}", flush=True)
    for problem, count in errors.items():
        print(f"    {count} x {problem}")


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--orders", type=int, default=20000)
    options.add_argument("--users", type=int, default=16)
    options.add_argument("--seconds", type=float, default=5)
    options = options.parse_args()
    from smarth_xerox import config
    folder = tempfile.TemporaryDirectory()
    config.DATABASE, config.STORAGE = Path(folder.name) / "db.sqlite3", Path(folder.name) / "files"
    config.DATABASE_URL, url, schema = "", os.getenv("SMX_TEST_POSTGRES", ""), f"load_{os.getpid()}"
    if url:
        if not any(host in url for host in ("127.0.0.1", "localhost")):
            sys.exit("Refusing to load a database that is not local.")
        import psycopg
        psycopg.connect(url, autocommit=True).execute(f"CREATE SCHEMA {schema}")
        config.DATABASE_URL = f"{url}?options=-csearch_path%3D{schema}"
    seed(options.orders)
    if url:
        psycopg.connect(url, autocommit=True).execute("ANALYZE")
    server = subprocess.Popen([sys.executable, str(ROOT / "app.py")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={
        **os.environ, "SMX_ENV": "development", "SMX_HOST": "127.0.0.1", "SMX_PORT": str(PORT), "SMX_PUBLIC_BASE_URL": f"http://127.0.0.1:{PORT}",
        "SMX_DATABASE": str(config.DATABASE), "SMX_STORAGE": str(config.STORAGE), "SMX_DATABASE_URL": config.DATABASE_URL,
        "SMX_TRUSTED_PROXY_CIDRS": "127.0.0.1/32", "SMX_MAX_HTTP_WORKERS": "64", "SMX_MAX_ACTIVE_DRAFTS_PER_SHOP": "10000"})
    try:
        for _ in range(100):
            try:
                expect(call("GET", "/api/health"), 200)
                break
            except OSError:
                time.sleep(0.1)
        _, _, reply = expect(call("POST", "/api/auth/login", json.dumps({"email": EMAIL, "password": PASSWORD}), {"Content-Type": "application/json"}), 200)
        staff = {"X-Shop-Slug": "load", "Cookie": "; ".join(cookie.split(";")[0] for cookie in reply.get_all("Set-Cookie"))}
        pdf = sample_pdf()
        previews = [upload(pdf) for _ in range(6)]
        print(f"{'PostgreSQL' if url else 'SQLite'}, {options.orders} past orders. Times in milliseconds.")
        print(f"{'':<24}{'users':>5}{'per sec':>9}{'P50':>8}{'P95':>8}{'P99':>8}{'errors':>8}")
        get = lambda path, headers=None: lambda _: expect(call("GET", path, headers=headers), 200)
        look = lambda n: expect(call("GET", f"{BASE}/documents/{previews[n % 6][1]}/preview?page={n % 4 + 1}", headers=previews[n % 6][0]), 200)
        for name, users, action in (
                ("Health check", options.users, get("/api/health")), ("Shop page data", options.users, get(BASE)),
                ("Main script file", options.users, get("/static/app.js")), ("Shop dashboard", options.users, get("/api/admin/dashboard", staff)),
                ("Order list", options.users, get("/api/admin/orders?limit=25", staff)), ("Order search", options.users, get("/api/admin/orders?search=notes-77", staff)),
                ("Preview seen before", 1, look), ("Preview seen before", 6, look), ("Whole order placed", options.users, lambda _: order(pdf))):
            measure(name, users, options.seconds, action)
    finally:
        server.terminate()
        server.wait(60)
        folder.cleanup()
        if url:
            psycopg.connect(url, autocommit=True).execute(f"DROP SCHEMA {schema} CASCADE")


if __name__ == "__main__":
    main()
