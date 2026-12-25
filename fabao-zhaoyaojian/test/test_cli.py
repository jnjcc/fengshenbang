# -*- coding: utf-8 -*-
import unittest
from unittest import mock
from typing import List, Tuple, Any
import tempfile
from pathlib import Path
import contextlib
import sqlite3
import io
import json
import os

from .utils import add_import_path
_ROOT = add_import_path()
import cli

_SQLITE_DDL = """\
-- @backend: sqlite
-- @connection: sqlite:///{db}
-- @description: Orders for CLI tests
{extra}
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    amount REAL NOT NULL,
    status TEXT
);
"""

class TestCLI(unittest.TestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.tmp_path_ = Path(temp_dir)
        self.db_path_ = self.tmp_path_ / "orders.db"
        self.registry_ = self.tmp_path_ / "registry" / "tables.json"
        with contextlib.closing(sqlite3.connect(self.db_path_)) as conn:
            conn.executescript(
                """
                CREATE TABLE orders (
                id INTEGER PRIMARY KEY, amount REAL NOT NULL, status TEXT
                );
                INSERT INTO orders (amount, status) VALUES (10.5, 'paid'),
                (20.0, 'paid'), (5.5, 'refunded');
                """
            )
            conn.commit()

    def write_ddl(self, extra: str = "", name: str = "orders.sql") -> Path:
        path = self.tmp_path_ / name
        path.write_text(
            _SQLITE_DDL.format(db=self.db_path_, extra=extra), encoding="utf-8"
        )
        return path

    def run_cli(self, *argv: str) -> Tuple[int, str]:
        """Run CLI with the temporary registry, returns (exit_code, stdout)"""
        command, rest = argv[0], list(argv[1:])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli.main([command, "--registry", str(self.registry_), *rest])
        return code, buffer.getvalue()

    def run_json(self, *argv: str) -> Tuple[int, dict[str, Any]]:
        code, out = self.run_cli(*argv)
        return code, json.loads(out)

    def register(
        self, *extra_args: List[str], ddl: Path | None = None
    ) -> dict[str, Any]:
        ddl = ddl or self.write_ddl()
        code, payload = self.run_json("register", "--ddl", str(ddl), *extra_args)
        self.assertEqual(code, 0, payload)
        return payload

    def assert_failure(
        self, code: int, payload: dict[str, Any], errcode: str, exit_code: int = 2
    ) -> None:
        self.assertEqual(code, exit_code, payload)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], errcode)

    def table_exists(self) -> bool:
        with contextlib.closing(sqlite3.connect(self.db_path_)) as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE name = 'orders'"
            ).fetchall()
        return bool(rows)

    def test_register(self):
        ddl = self.write_ddl()
        payload = self.register(ddl=ddl)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["registry"], str(self.registry_))
        table = payload["table"]
        self.assertEqual(table["key"], "orders")
        self.assertEqual(table["name"], "orders")
        self.assertEqual(table["backend"], "sqlite")
        ## self.assertEqual(table["path"], str(ddl.resolve()))
        self.assertEqual(len(table["columns"]), 3)
        saved = json.loads(self.registry_.read_text(encoding="utf-8"))
        self.assertIn("orders", saved["tables"])

    def test_register_key_directive(self):
        ddl = self.write_ddl(extra="-- @key: My_Orders")
        payload = self.register(ddl=ddl)
        self.assertEqual(payload["table"]["key"], "my_orders")
        code, payload = self.run_json(
            "query", "--table", "my_orders", "--sql", "SELECT count(*) AS n FROM orders",
            "--format", "json"
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["rows"], [[3]])

    def test_register_duplicate(self):
        self.register()
        code, payload = self.run_json("register", "--ddl", str(self.write_ddl()))
        self.assert_failure(code, payload, "KEY_EXISTS")
        self.assertIn("--force", payload["hint"])
        payload = self.register("--force")
        self.assertTrue(payload["ok"])

    def test_register_verify_failure_not_saved(self):
        ddl = self.write_ddl(extra="-- @table: main.no_such_table")
        code, payload = self.run_json("register", "--ddl", str(ddl), "--verify")
        self.assert_failure(code, payload, "QUERY_ERROR")
        self.assertFalse(self.registry_.exists())

    def test_register_ddl_error(self):
        ## no `@backend`, and it can't be inferred from an unset env variable
        ddl = self.tmp_path_ / "no_backend.sql"
        ddl.write_text(
            "-- @connection: env:ZHAOYAOJIAN_TEST_UNSET_DSN\n"
            "CREATE TABLE t (id INT);\n",
            encoding="utf-8"
        )
        with mock.patch.dict("os.environ"):
            os.environ.pop("ZHAOYAOJIAN_TEST_UNSET_DSN", None)
            code, payload = self.run_json("register", "--ddl", str(ddl))
        self.assert_failure(code, payload, "DDL_ERROR")
        self.assertIn("backend", payload["message"])
        self.assertIn("@backend", payload["hint"])
        self.assertFalse(self.registry_.exists())

    def test_list(self):
        code, payload = self.run_json("list", "--format", "json")
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["count"], 0)

        self.register()
        code, payload = self.run_json("list", "--format", "json")
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["tables"][0]["key"], "orders")
        ## self.assertTrue(payload["tables"][0]["path"])

        code, out = self.run_cli("list", "--format", "md")
        self.assertEqual(code, 0, out)
        self.assertIn("| orders | sqlite | 3 | 0 |", out)

    def test_describe(self):
        self.register()
        for name in ["orders", "ORDERS", "main.orders"]:
            code, payload = self.run_json("describe", name, "--format", "json")
            self.assertEqual(code, 0, payload)
            self.assertEqual(payload["table"]["key"], "orders")
        code, out = self.run_cli("describe", "orders", "--format", "md")
        self.assertEqual(code, 0, out)
        self.assertIn("# orders", out)
        self.assertIn("Orders for CLI tests", out)
        self.assertIn("| column | type | nullable | meaning |\n", out)

    def test_derive(self):
        self.register(ddl=self.write_ddl(extra=(
            "-- @derived: paid_{n}: sum(case when status = 'paid' "
            "then amount * {n} else 0 end) -- paid x{n}\n"
            "-- @derived: paid_avg_{n}: paid_{n} / count(id)"
        )))
        code, payload = self.run_json(
            "derive", "orders", "paid_avg_2", "paid_1", "--format", "json"
        )
        self.assertEqual(code, 0, payload)
        expr = payload["derived"][0]["expression"]
        self.assertEqual(
            expr, "sum(case when status = 'paid' then amount * 2 else 0 end)"
            " / count(id)"
        )
        self.assertEqual(payload["derived"][1]["meaning"], "paid x1")
        code, payload = self.run_json(
            "query", "--table", "orders", "--format", "json",
            "--sql", f"SELECT {expr} AS v FROM orders"
        )
        self.assertEqual(code, 0, payload)
        self.assertAlmostEqual(payload["rows"][0][0], 61.0 / 3)

        code, out = self.run_cli("describe", "orders", "--format", "md")
        self.assertIn("| paid_avg_{n} | `paid_{n} / count(id)` |  |", out)
        code, payload = self.run_json("derive", "orders", "nosuch")
        self.assert_failure(code, payload, "NOT_EXISTS")

    def test_describe_not_registered(self):
        code, payload = self.run_json("describe", "nosuch")
        self.assert_failure(code, payload, "NOT_EXISTS")

    def test_query_json(self):
        self.register()
        code, payload = self.run_json(
            "query", "--table", "orders", "--format", "json",
            "--sql", "SELECT id, status FROM orders ORDER BY id"
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["columns"], ["id", "status"])
        self.assertEqual(payload["rows"], [[1, "paid"], [2, "paid"], [3, "refunded"]])
        self.assertEqual(payload["row_count"], 3)
        self.assertFalse(payload["truncated"])
        self.assertEqual(payload["backend"], "sqlite")

    def test_query_markdown(self):
        self.register()
        code, out = self.run_cli(
            "query", "--table", "orders", "--sql", "SELECT id, status FROM orders",
            "--format", "md"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("| id | status |", out)

    def test_query_max_rows(self):
        self.register()
        code, payload = self.run_json(
            "query", "--table", "orders", "--format", "json", "--max-rows", "2",
            "--sql", "SELECT id FROM orders ORDER BY id"
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["rows"], [[1], [2]])
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["max_rows"], 2)

    def test_query_masked(self):
        code, out = self.run_cli(
            "query", "--connection", "postgres://u:SECRET@h/db", "--sql", "SELECT 1"
        )
        payload = json.loads(out)
        self.assertEqual(code, 2)
        self.assertNotIn("SECRET", out)
        self.assertIn("u:***@h", out)
