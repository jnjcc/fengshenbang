# -*- coding: utf-8 -*-
"""Query engine backends: Doris (MySQL protocol), Clickhouse, SQLite, etc"""
from typing import List, Tuple, Set, Any, ClassVar
import time
import urllib.parse
from .errors import ErrorCode, ZhaoyaoError
from .base import Backend, register_backend, mask_connection

@register_backend
class DorisBackend(Backend):
    name: ClassVar[str] = "doris"
    schemes: ClassVar[Set[str]] = {"doris", "mysql", "mysql+pymysql"}

    def __init__(self, url: str):
        """mysql+pymysql://user:passwd@host:port/database"""
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in self.schemes:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"Connection {masked} not a valid Doris DSN",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Use `doris://user:pass@host:9030/db` or `env:DSN_NAME`"
            )
        if not parsed.hostname:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"Doris DSN missing host: {masked}",
                errcode=ErrorCode.CONNECTION_ERROR
            )
        self.host_ = parsed.hostname
        self.port_ = parsed.port or 9030
        self.user_ = urllib.parse.unquote(parsed.username or "")
        self.passwd_ = urllib.parse.unquote(parsed.password or "")
        self.database_ = (parsed.path or "").lstrip("/") or None

    def _execute(
        self, sqlstr: str, limit: int, timeout: int, table: str = "",
        columns: List[str] | None = None
    ) -> Tuple[List[str], List[List[Any]]]:
        try:
            import pymysql
        except ImportError:
            raise ZhaoyaoError(
                errmsg="`pymysql` package needed for the Doris backend",
                errcode=ErrorCode.PACKAGE_MISSING,
                hint="Install with `pip install pymysql`"
            )
        try:
            conn = pymysql.connect(
                host=self.host_, port=self.port_, user=self.user_,
                password=self.passwd_, database=self.database_,
                charset="utf8mb4", autocommit=True,
                connect_timeout=min(10, timeout),
                read_timeout=timeout, write_timeout=timeout
            )
        except pymysql.err.MySQLError as exc:
            raise ZhaoyaoError(
                errmsg=self.redact(
                    f"Connect to Doris failed {self.host_}:{self.port_}: {exc}"
                ),
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Check the DSN, and that the account is valid"
            )
        try:
            with conn.cursor() as cursor:
                try:
                    cursor.execute(f"SET SESSION query_timeout = {int(timeout)}")
                except pymysql.err.MySQLError:
                    pass
                try:
                    cursor.execute(sqlstr)
                    columns = []
                    if cursor.description:
                        columns = [desc[0] for desc in cursor.description]
                    return columns, cursor.fetchmany(limit)
                except pymysql.err.MySQLError as exc:
                    raise ZhaoyaoError(
                        errmsg=self.redact(f"Doris query failed: {exc}"),
                        errcode=ErrorCode.QUERY_ERROR
                    )
        finally:
            conn.close()

@register_backend
class ClickHouseBackend(Backend):
    name: ClassVar[str] = "clickhouse"
    schemes: ClassVar[Set[str]] = {"clickhouse", "clickhouses"}

    def __init__(self, url: str):
        """clickhouse://user:passwd@host:port/database"""
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in self.schemes:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"Connection {masked} not a valid ClickHouse DSN",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Use `clickhouse://user:pass@host:8123/db`"
            )
        if not parsed.hostname:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"ClickHouse DSN missing host: {masked}",
                errcode=ErrorCode.CONNECTION_ERROR
            )
        params = urllib.parse.parse_qs(parsed.query)
        self.secure_ = (
            scheme == "clickhouses" or
            params.get("secure", ["0"])[0].lower() in ["1", "true", "yes"]
        )
        self.host_ = parsed.hostname
        self.port_ = parsed.port or (8443 if self.secure_ else 8123)
        self.user_ = urllib.parse.unquote(parsed.username or "default")
        self.passwd_ = urllib.parse.unquote(parsed.password or "")
        self.database_ = (parsed.path or "").strip("/") or None
        if params.get("database"):
            self.database_ = params["database"][0]

    def _execute(
        self, sqlstr: str, limit: int, timeout: int, table: str = "",
        columns: List[str] | None = None
    ) -> Tuple[List[str], List[List[Any]]]:
        try:
            import clickhouse_connect
            from clickhouse_connect.driver.exceptions import ClickHouseError
        except ImportError:
            raise ZhaoyaoError(
                errmsg="`clickhouse_connect` package needed for ClickHouse backend",
                errcode=ErrorCode.PACKAGE_MISSING,
                hint="Install with `pip install clickhouse_connect`"
            )
        try:
            client = clickhouse_connect.get_client(
                host=self.host_, port=self.port_, username=self.user_,
                password=self.passwd_, database=self.database_,
                secure=self.secure_, connect_timeout=min(10, timeout),
                send_receive_timeout=timeout,
                settings={"max_execution_time": int(timeout)}
            )
        except ClickHouseError as exc:
            raise ZhaoyaoError(
                errmsg=self.redact(
                    f"Connect to ClickHouse failed {self.host_}:{self.port_}: {exc}"
                ),
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Check the DSN scheme, port and `?secure=` / `?database=` values"
            )
        try:
            try:
                result = client.query(sqlstr)
            except ClickHouseError as exc:
                raise ZhaoyaoError(
                    errmsg=self.redact(f"ClickHouse query failed: {exc}"),
                    errcode=ErrorCode.QUERY_ERROR
                )
            columns = list(result.column_names or [])
            rows = list(result.result_rows or [])
            rows = rows[:limit]
            return columns, rows
        finally:
            client.close()

@register_backend
class SQLiteBackend(Backend):
    name: ClassVar[str] = "sqlite"
    schemes: ClassVar[Set[str]] = {"sqlite"}

    def __init__(self, url: str):
        """Supported DSN types:
        - `sqlite:///` for relative path
        - `sqlite:////` for absolute path
        - `sqlite:///:memory:` or `sqlite://` for in-memory
        """
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in self.schemes:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"Connection {masked} not a valid SQLite DSN",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Use `sqlite:`"
            )
        ## `sqlite:///./db`, `sqlite:////path/to/db` or `sqlite://`
        path = parsed.path[1:] or ":memory:"
        ## parsed.query == "mode=ro&cache=shared"
        ## open read-only unless the DSN sets `mode=` explicitly
        query = parsed.query
        params = urllib.parse.parse_qs(query)
        if "mode" not in params:
            query = f"{query}&mode=ro" if query else "mode=ro"
        self.database_ = urllib.parse.urlunparse(
            ## (scheme, netloc, path, params, query, fragment
            ("file", "", path, "", query, "")
        )

    def _execute(
        self, sqlstr: str, limit: int, timeout: int, table: str = "",
        columns: List[str] | None = None
    ) -> Tuple[List[str], List[List[Any]]]:
        import sqlite3
        try:
            conn = sqlite3.connect(self.database_, uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise ZhaoyaoError(
                errmsg=f"Connect to SQLite failed {self.database_}: {exc}",
                errcode=ErrorCode.CONNECTION_ERROR,
            )
        started = time.monotonic()
        deadline = started + timeout
        conn.set_progress_handler(
            lambda: 1 if time.monotonic() > deadline else 0, 1000
        )
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(sqlstr)
                columns = []
                if cursor.description:
                    columns = [desc[0] for desc in cursor.description]
                return columns, cursor.fetchmany(limit)
            except sqlite3.Error as exc:
                raise ZhaoyaoError(
                    errmsg=f"SQLite query failed: {exc}",
                    errcode=ErrorCode.QUERY_ERROR
                )
        finally:
            conn.close()
