# -*- coding: utf-8 -*-
import unittest
import os
import tempfile
from pathlib import Path
import contextlib
import sqlite3

from .utils import add_import_path
_ROOT = add_import_path()

from zhaoyaojian import base, backends, ZhaoyaoError

class TestBackends(unittest.TestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.tmp_path_ = Path(temp_dir)

    def test_base_backend(self):
        connection = "mysql+pymysql://user:passwd@host:port/database"
        masked = base.mask_connection(connection)
        self.assertEqual(masked, "mysql+pymysql://user:***@host:port/database")
        self.assertEqual(base.infer_backend(connection), "doris")

        env_name = "ZHAOYAOJIAN_TEST_BASE_BACKEND"
        old_val = os.environ.get(env_name, None)
        os.environ[env_name] = "clickhouse://user@host/db"
        try:
            self.assertEqual(base.infer_backend(f"env:{env_name}"), "clickhouse")
        finally:
            if old_val is None:
                os.environ.pop(env_name, None)
            else:
                os.environ[env_name] = old_val

    def test_masking(self):
        self.assertEqual(
            base.mask_connection("doris://u:p@ss@h:9030/db failed"),
            "doris://u:***@h:9030/db failed"
        )
        self.assertEqual(
            base.mask_connection("doris://u@h:9030/db"), "doris://u@h:9030/db"
        )
        exc = ZhaoyaoError(
            errmsg="cannot reach clickhouse://u:SECRET@h:8123/db",
            hint="retry mysql://u:SECRET@h/db"
        )
        payload = exc.to_dict()
        self.assertNotIn("SECRET", payload["message"])
        self.assertNotIn("SECRET", payload["hint"])

        backend = backends.DorisBackend("doris://u:s3cr%40t@h:9030/db")
        self.assertEqual(backend.passwd_, "s3cr@t")
        redacted = backend.redact("Access denied (using password: s3cr@t)")
        self.assertEqual(redacted, "Access denied (using password: ***)")

    def test_doris_backend(self):
        doris_dns = "doris://dtest:dpass@dhost:8090/doris_db"
        backend = backends.DorisBackend(doris_dns)
        self.assertEqual(backend.host_, "dhost")
        self.assertEqual(backend.port_, 8090)
        self.assertEqual(backend.database_, "doris_db")

    def test_sqlite_backend(self):
        db_path = self.tmp_path_ / "sqlite.db"
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE orders (
                id INTEGER PRIMARY KEY, amount REAL, status TEXT
                );
                INSERT INTO orders (amount, status) VALUES (10.5, 'paid'),
                (20.0, 'paid'), (5.5, 'refunded');
                """
            )
            conn.commit()
        backend = backends.SQLiteBackend(f"sqlite:///{db_path}")
        result = backend.query(
            """
            SELECT amount, status
            FROM orders
            WHERE amount = 5.5
            """
        )
        self.assertEqual(result.columns, ["amount", "status"])
        self.assertEqual(result.rows[0], (5.5, "refunded"))
        self.assertFalse(result.truncated)
        self.assertEqual(result.backend, "sqlite")

    def test_markdown_null(self):
        result = base.QueryResult(
            columns=["id", "status", "note"],
            rows=[(1, None, "None"), (2, "a|b", b"\x01\xff")]
        )
        self.assertEqual(
            result.describe_markdown().splitlines()[2:],
            ["| 1 | NULL | None |", "| 2 | a\\|b | 0x01ff |"]
        )

    def test_sqlite_url_paths(self):
        db_path = self.tmp_path_ / "url.db"
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.execute("CREATE TABLE t (id INTEGER)")
            conn.commit()
        sqlstr = "SELECT count(*) FROM t"
        absolute = backends.SQLiteBackend(f"sqlite:///{db_path.resolve()}")
        self.assertEqual(absolute.query(sqlstr).rows[0], (0,))
        with contextlib.chdir(self.tmp_path_):
            relative = backends.SQLiteBackend("sqlite:///url.db")
            self.assertEqual(relative.query(sqlstr).rows[0], (0,))
