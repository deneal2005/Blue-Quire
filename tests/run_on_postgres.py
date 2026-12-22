"""Run the same tests on PostgreSQL: python tests/run_on_postgres.py [test names]

SMX_TEST_POSTGRES must point at a throwaway database. Each test database becomes
its own schema, so tests stay separate and can run side by side.
"""
import hashlib
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
URL = os.environ["SMX_TEST_POSTGRES"]
if not any(host in URL for host in ("127.0.0.1", "localhost", "host=/")):
    sys.exit("Refusing to run tests on a database that is not local.")

import psycopg

from smarth_xerox import config, db, documents
from smarth_xerox.postgres import Connection, Pool

config.DATABASE_URL = URL
pools: dict[str, Pool] = {}
latest = [None]
# These upgrade an old SQLite file, step by step. A PostgreSQL site starts new.
SQLITE_ONLY = {"test_shops_from_before_approval_stay_open", "test_existing_shops_get_a_free_month_when_billing_is_added"}


def connect(database=None):
    name = "t" + hashlib.sha256(str(database or config.DATABASE).encode()).hexdigest()[:24]
    if name not in pools:
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {name}")
        pools[name] = Pool(URL, options=f"-c search_path={name}")
    latest[0] = pools[name]
    return pools[name].connect()


def drop_schemas(_test=None):
    for name, pool in list(pools.items()):
        pool.close()
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {name} CASCADE")
        del pools[name]


def executemany(conn, sql, rows):
    for row in rows:
        conn.execute(sql, row)


db.connect = connect
documents.connect = lambda: latest[0].connect()  # Files belong to the database the test is using.
Connection.executemany = executemany


def without_sqlite_only(suite):
    kept = unittest.TestSuite()
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            kept.addTest(without_sqlite_only(item))
        elif item.id().rsplit(".", 1)[-1] in SQLITE_ONLY:
            print("SQLite only:", item.id())
        else:
            kept.addTest(item)
    return kept


class Result(unittest.TextTestResult):
    def stopTest(self, test):
        super().stopTest(test)
        drop_schemas()


if __name__ == "__main__":
    loader = unittest.defaultTestLoader
    names = sys.argv[1:]
    suite = loader.loadTestsFromNames(names) if names else loader.discover(str(ROOT / "tests"))
    sys.exit(not unittest.TextTestRunner(resultclass=Result).run(without_sqlite_only(suite)).wasSuccessful())
