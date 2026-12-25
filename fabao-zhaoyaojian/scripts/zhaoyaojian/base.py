# -*- coding: utf-8 -*-
import os
import time
from typing import Any, List, Tuple, Set, ClassVar
from pydantic import BaseModel, Field
from abc import ABC, abstractmethod
import urllib.parse
from .errors import ErrorCode, ZhaoyaoError
from .output import OutputFormat, markdown_cell, mask_connection, has_password

class QueryResult(BaseModel):
    columns: List[str] = Field(default_factory=list)
    rows: List[Tuple[Any, ...]] = Field(default_factory=list)
    truncated: bool = False
    elapsed_ms: int = 0
    backend: str = ""
    warnings: List[str] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()

    def describe(self, otype: OutputFormat) -> str:
        if otype == OutputFormat.JSON:
            return self.model_dump_json(indent=2)
        elif otype == OutputFormat.MARKDOWN:
            return self.describe_markdown()

    def describe_markdown(self) -> str:
        if not self.columns:
            return "0 rows"
        ## use BaseModel.model_dump() to avoid non-serializable types from SQL
        ## query, e.g. decimal.Decimal, datetime.datetime, etc
        jsonified = self.model_dump()
        lines: List[str] = [
            "| " + " | ".join([col for col in jsonified["columns"]]) + " |",
            "| " + " | ".join(["---" for _ in jsonified["columns"]]) + " |"
        ]

        for row in jsonified["rows"]:
            lines.append(
                "| " + " | ".join(markdown_cell(v) for v in row) + " |"
            )
        return "\n".join(lines)

class Backend(ABC):
    name: ClassVar[str] = ""
    schemes: ClassVar[Set[str]] = set()

    def query(
        self, sqlstr: str, max_rows: int = 5000, timeout: int = 60,
        table: str = "", columns: List[str] | None = None
    ) -> QueryResult:
        """`table` is the registered name (`db.table`) the SQL refers to;
        backends that map a table onto something else than a catalog entry
        (e.g. `hdfs`, a path) use it to expose that name. Others ignore it.

        `columns` are the DDL column names of that table, in DDL order;
        backends reading files without a header (`hdfs` csv/tsv) name the
        file columns after them. Others ignore it.
        """
        btime = time.monotonic()
        names, rows = self._execute(
            sqlstr, max_rows + 1, timeout, table, columns=columns
        )
        truncated = len(rows) > max_rows
        if truncated:
            rows = rows[:max_rows]
        elapsed_ms = int((time.monotonic() - btime) * 1000)
        warnings: List[str] = []
        if truncated:
            warnings.append(
                f"Result truncated to {max_rows} rows; "
                "raise --max-rows or narrow the query"
            )
        return QueryResult(
            columns=names, rows=[tuple(row) for row in rows],
            truncated=truncated, elapsed_ms=elapsed_ms, backend=self.name,
            warnings=warnings
        )

    def redact(self, text: str) -> str:
        """Replace the parsed password in driver messages, e.g. `str(exc)`"""
        passwd = getattr(self, "passwd_", "")
        ## short passwords would garble unrelated text of the message
        if len(passwd) >= 5:
            text = text.replace(passwd, "***")
        return mask_connection(text)

    @abstractmethod
    def _execute(
        self, sqlstr: str, limit: int, timeout: int, table: str = "",
        columns: List[str] | None = None
    ) -> Tuple[List[str], List[List[Any]]]:
        raise NotImplementedError

## register backends
_REGISTRY: dict[str, type[Backend]] = {}

def register_backend(cls: type[Backend]) -> type[Backend]:
    _REGISTRY[cls.name] = cls
    return cls

def resolve_connection(connection: str) -> str:
    """Expand `env:VAR` and return the real DSN"""
    if connection.startswith("env:"):
        var = connection[4:].strip()
        value = os.environ.get(var)
        if not value:
            raise ZhaoyaoError(
                errmsg=f"Env variable {var} not set",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint=f"Export {var} with the DSN before running the query"
            )
        return value.strip()
    return connection

def available_backends() -> List[str]:
    return list(_REGISTRY.keys())

def infer_backend(connection: str) -> str | None:
    url = resolve_connection(connection)
    parsed = urllib.parse.urlparse(url)
    for name, cls in _REGISTRY.items():
        if parsed.scheme.lower() in cls.schemes:
            return name
    return None

def make_backend(connection: str, backend: str | None = None) -> Backend:
    if backend is None:
        backend = infer_backend(connection)
    if backend is None:
        masked = mask_connection(connection)
        raise ZhaoyaoError(
            errmsg=f"can not infer backend from {masked}",
            errcode=ErrorCode.CONNECTION_ERROR,
            hint="Provide a backend using --backend"
        )
    backend = backend.lower()
    if backend not in _REGISTRY:
        raise ZhaoyaoError(
            errmsg=f"backend {backend} not supported",
            errcode=ErrorCode.CONNECTION_ERROR,
            hint=f"Use one of: {', '.join(available_backends())}"
        )
    url = resolve_connection(connection)
    return _REGISTRY[backend](url)
