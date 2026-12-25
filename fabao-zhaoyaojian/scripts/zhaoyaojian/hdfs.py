# -*- coding: utf-8 -*-
"""HDFS backend: SQL over files stored on HDFS (libhdfs)"""
from typing import Any, Dict, List, Tuple, Set, ClassVar
import fnmatch
import re
import threading
import urllib.parse
from .errors import ErrorCode, ZhaoyaoError
from .base import Backend, register_backend, mask_connection
from . import sqls

## glob metacharacters of a path segment
_GLOB_CHARS = re.compile(r"[*?\[\]{}]")

## pyarrow dataset format of a path, by extension of its last segment;
## `tsv` is csv with a tab delimiter
_FILE_FORMATS: Dict[str, str] = {
    ".parquet": "parquet", ".pq": "parquet", ".orc": "orc",
    ".csv": "csv", ".tsv": "tsv", ".json": "json", ".jsonl": "json",
    ".ndjson": "json", ".arrow": "arrow", ".feather": "arrow",
    ".ipc": "arrow",
}

## formats whose column names come from a header row, see `?header=`
_CSV_FORMATS = ("csv", "tsv")

## the local relation the pyarrow dataset is registered as
_DATASET_ALIAS = "_zhaoyaojian_hdfs"

def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'

def _expand_braces(pattern: str) -> List[str]:
    """`{a,b}` alternatives of a glob segment, which `fnmatch` lacks:
    `part-{0,1}.pq` -> ["part-0.pq", "part-1.pq"]"""
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    head, tail = pattern[:match.start()], pattern[match.end():]
    expanded: List[str] = []
    for option in match.group(1).split(","):
        for item in _expand_braces(head + option + tail):
            if item not in expanded:
                expanded.append(item)
    return expanded

@register_backend
class HDFSBackend(Backend):
    """SQL over files stored on HDFS.

    pyarrow reads the files over HDFS and exposes them as a dataset; DuckDB
    runs the SQL over that dataset locally. The DSN path is a file, a glob or
    a directory (scanned recursively), and Hive-style `key=value` partition
    directories become columns. Access is read-only: nothing the SQL does can
    write back to HDFS, and DuckDB runs with external access disabled, so the
    SQL cannot read or write local files either.

    `hdfs://` goes through libhdfs (JVM) and needs no datanode address.
    """
    name: ClassVar[str] = "hdfs"
    schemes: ClassVar[Set[str]] = {"hdfs", "afs"}

    def __init__(self, url: str):
        """`hdfs://[user@]namenode[:8020]/abs/path[/part=value]`, with
        optional `?format=parquet&partitioning=hive` query parameters, and
        for csv/tsv `?header=true` when the files have a header row.

        The host may be left out (`hdfs:///path`), which uses the client's
        `fs.defaultFS`.
        """
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in self.schemes:
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"Connection {masked} not a valid HDFS DSN",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Use `hdfs://namenode:8020/abs/path` or `env:DSN_NAME`"
            )
        self.host_ = parsed.hostname or ""
        self.port_ = parsed.port or 0
        self.user_ = urllib.parse.unquote(parsed.username or "")
        self.path_ = urllib.parse.unquote(parsed.path or "")
        if not self.path_.strip("/"):
            masked = mask_connection(url)
            raise ZhaoyaoError(
                errmsg=f"HDFS DSN missing a path: {masked}",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint="Point the DSN at a file, a glob or a directory on HDFS"
            )
        params = urllib.parse.parse_qs(parsed.query)
        self.format_ = (
            params.get("format", [""])[0].strip().lower() or
            self._infer_format(self.path_)
        )
        if self.format_ not in _FILE_FORMATS.values():
            raise ZhaoyaoError(
                errmsg=f"Unsupported HDFS file format `{self.format_}`",
                errcode=ErrorCode.CONNECTION_ERROR,
                hint=(
                    "Set `?format=` to one of: "
                    f"{', '.join(sorted(set(_FILE_FORMATS.values())))}"
                )
            )
        ## `partitioning=hive` turns `dt=.../` dirs into columns; `none` keeps
        ## the raw file list
        self.partitioning_ = params.get("partitioning", ["hive"])[0].lower()

        ## csv/tsv only: by default (`header=false`) the first row is data,
        ## and the columns are named after the DDL, or `f0, f1, ...` without
        ## one; `header=true` takes the names from the first row. Other
        ## formats ignore `?header=`
        self.header_ = False
        if self.format_ in _CSV_FORMATS:
            header = params.get("header", ["false"])[0].strip().lower()
            if header not in ("true", "false"):
                raise ZhaoyaoError(
                    errmsg=f"Invalid `?header={header}` in the HDFS DSN",
                    errcode=ErrorCode.CONNECTION_ERROR,
                    hint="Use `?header=true` or `?header=false`"
                )
            self.header_ = (header == "true")

    @staticmethod
    def _infer_format(path: str) -> str:
        """Format from the extension of the last path segment, parquet by
        default (a directory or a partition dir has no useful extension)"""
        last = [seg for seg in path.split("/") if seg]
        if last:
            ext = "." + last[-1].rsplit(".", 1)[-1].lower() \
                if "." in last[-1] else ""
            if ext in _FILE_FORMATS:
                return _FILE_FORMATS[ext]
        return "parquet"

    def _relation_alias(self) -> str:
        """Relation (table or view) name from the path: the last segment that is
        neither a `key=value` partition directory nor a glob pattern"""
        ## Hive-style partition directory, e.g. `dt=2026-12-01`
        partition = re.compile(r"^[^/=]+=.*$")

        segments = [seg for seg in self.path_.split("/") if seg]
        while segments:
            last = segments[-1]
            if not (partition.match(last) or _GLOB_CHARS.search(last)):
                break
            segments.pop()
        return segments[-1] if segments else ""

    def _view_pairs(self, table: str) -> List[Tuple[str, str]]:
        """`(schema, view)` pairs to create, so that the SQL can use the
        registered name (`db.table`), its bare name, or the path alias.
        An empty schema means `main`."""
        views: List[Tuple[str, str]] = []
        alias = self._relation_alias()
        if alias:
            views.append(("", alias))
        if table:
            parts = [
                sqls.unquote(part)
                for part in sqls.split_tabname(table.strip()) if part.strip()
            ]
            if parts:
                views.append(("", parts[-1]))
            if len(parts) >= 2:
                views.append((parts[-2], parts[-1]))
        unique: List[Tuple[str, str]] = []
        for view in views:
            if view not in unique:
                unique.append(view)
        return unique

    def _filesystem(self, pafs: Any) -> Any:
        ## host with `"default"` makes libhdfs use `fs.defaultFS`
        kwargs: Dict[str, Any] = {"host": self.host_ or "default"}
        if self.host_ and self.port_:
            kwargs["port"] = self.port_
        if self.user_:
            kwargs["user"] = self.user_
        try:
            return pafs.HadoopFileSystem(**kwargs)
        except Exception as exc:
            ## `hdfs://` failures are libhdfs failures, and those are the
            ## ones the hint has to explain
            raise ZhaoyaoError(
                errmsg=self.redact(
                    f"Connect to HDFS failed "
                    f"{self.host_ or 'default'}:{self.port_ or ''}: {exc}"
                ),
                errcode=ErrorCode.CONNECTION_ERROR,
                hint=(
                    "`pyarrow.fs.HadoopFileSystem` needs a JVM and libhdfs: "
                    "set JAVA_HOME, and ARROW_LIBHDFS_DIR when libhdfs is not "
                    "on the loader path; check the namenode host and port"
                )
            )

    def _glob(self, pafs: Any, filesystem: Any) -> Tuple[str, List[str]]:
        """`(base_dir, files)` of a glob path: `base_dir` is the directory
        above the first glob segment, and each matched directory contributes
        the files under it. `pads.dataset` does not expand globs itself."""
        ## file names pyarrow skips when it scans a directory (`_SUCCESS`,
        ## `_temporary/`, `.crc`), skipped as well when a glob is expanded
        hidden_prefixes = ("_", ".")

        segments = [seg for seg in self.path_.split("/") if seg]
        first = next(
            indx for indx, seg in enumerate(segments) if _GLOB_CHARS.search(seg)
        )
        base_dir = "/" + "/".join(segments[:first])
        current = [base_dir]
        for seg in segments[first:]:
            patterns = _expand_braces(seg)
            matched = []
            for directory in current:
                for info in filesystem.get_file_info(
                    pafs.FileSelector(directory, allow_not_found=True)
                ):
                    if info.base_name.startswith(hidden_prefixes):
                        continue
                    if any(
                        fnmatch.fnmatchcase(info.base_name, pattern)
                        for pattern in patterns
                    ):
                        matched.append(info)
            ## only directories can hold the next segment
            current = [
                info.path for info in matched
                if info.type == pafs.FileType.Directory
            ]
        files: List[str] = []
        for info in matched:
            if info.type == pafs.FileType.File:
                files.append(info.path)
            elif info.type == pafs.FileType.Directory:
                for child in filesystem.get_file_info(
                    pafs.FileSelector(info.path, recursive=True)
                ):
                    hidden = any(
                        part.startswith(hidden_prefixes)
                        for part in child.path[len(info.path):].split("/")
                        if part
                    )
                    if child.type == pafs.FileType.File and not hidden:
                        files.append(child.path)
        return base_dir, sorted(files)

    def _file_format(self, pads: Any, names: List[str] | None = None) -> Any:
        """pyarrow file format; for headerless csv/tsv (`header=false`, the
        default), `names` are the file column names in order, and without
        them the columns are `f0, f1, ...`. Files with a header row
        (`header=true`) keep its names."""
        if self.format_ not in _CSV_FORMATS:
            return self.format_
        import pyarrow.csv as pacsv
        read_options = pacsv.ReadOptions(
            column_names=(names or None),
            autogenerate_column_names=((not self.header_) and (not names)),
        )
        parse_options = pacsv.ParseOptions(
            delimiter="\t" if self.format_ == "tsv" else ","
        )
        return pads.CsvFileFormat(
            read_options=read_options, parse_options=parse_options
        )

    def _read_error(self, exc: Exception, names: List[str]) -> ZhaoyaoError:
        hint = (
            "Check the path or glob, the file `?format=`, and that "
            "the account can list and read the directory"
        )
        if names:
            hint += (
                f"; the file columns are named by position as "
                f"{', '.join(names)} (the DDL columns, partition columns "
                f"left out), so each file needs exactly "
                f"{len(names)} columns in that order"
            )
        return ZhaoyaoError(
            errmsg=self.redact(f"Cannot read {self.path_} from HDFS: {exc}"),
            errcode=ErrorCode.CONNECTION_ERROR, hint=hint
        )

    def _open(
        self, pads: Any, filesystem: Any, source: Any, options: Dict[str, Any],
        names: List[str]
    ) -> Any:
        try:
            return pads.dataset(
                source, format=self._file_format(pads, names),
                filesystem=filesystem, **options
            )
        except Exception as exc:
            raise self._read_error(exc, names)

    def _dataset(
        self, pads: Any, pafs: Any, filesystem: Any,
        ddl_columns: List[str] | None = None
    ) -> Any:
        """The pyarrow dataset of the DSN path. Headerless csv/tsv files
        (`header=false`, the default) take the `ddl_columns` names by
        position, leaving
        out the Hive partition keys: those come from `key=value`
        directories, not from the file. Without DDL columns they are
        `f0, f1, ...`."""
        partitioning = (
            None if self.partitioning_ in ("none", "false", "0", "")
            else self.partitioning_
        )
        source: Any = self.path_
        options: Dict[str, Any] = {"partitioning": partitioning}
        if _GLOB_CHARS.search(self.path_):
            try:
                base_dir, files = self._glob(pafs, filesystem)
            except Exception as exc:
                raise self._read_error(exc, [])
            if not files:
                raise ZhaoyaoError(
                    errmsg=f"Glob {self.path_} matched no files on HDFS",
                    errcode=ErrorCode.CONNECTION_ERROR,
                    hint=(
                        "Check the pattern; `*`, `?`, `[...]` and `{a,b}` "
                        "match within one path segment, and `_`/`.` files "
                        "are skipped"
                    )
                )
            ## the base dir keeps `key=value` dirs below it as columns
            source = files
            options["partition_base_dir"] = base_dir

        dataset = self._open(pads, filesystem, source, options, [])
        if not (
            self.format_ in _CSV_FORMATS and not self.header_ and ddl_columns
        ):
            return dataset
        ## the partition keys are known once pyarrow has discovered the
        ## files, so the dataset is opened again with the DDL names
        discovered = getattr(dataset, "partitioning", None)
        keys = {
            key.lower() for key in
            (discovered.schema.names if discovered is not None else [])
        }
        names = [col for col in ddl_columns if col.lower() not in keys]
        if not names:
            return dataset
        return self._open(pads, filesystem, source, options, names)

    def _execute(
        self, sqlstr: str, limit: int, timeout: int, table: str = "",
        columns: List[str] | None = None
    ) -> Tuple[List[str], List[List[Any]]]:
        try:
            import duckdb
        except ImportError:
            raise ZhaoyaoError(
                errmsg="`duckdb` package needed for the HDFS backend",
                errcode=ErrorCode.PACKAGE_MISSING,
                hint="Install with `pip install duckdb pyarrow`"
            )
        try:
            import pyarrow.dataset as pads
            import pyarrow.fs as pafs
        except ImportError:
            raise ZhaoyaoError(
                errmsg="`pyarrow` package needed for the HDFS backend",
                errcode=ErrorCode.PACKAGE_MISSING,
                hint="Install with `pip install pyarrow duckdb`"
            )
        dataset = self._dataset(
            pads, pafs, self._filesystem(pafs), ddl_columns=columns
        )
        ## no local files, no ATTACH, no extension installs: the SQL sees
        ## the registered dataset and in-memory views only
        conn = duckdb.connect(
            database=":memory:", config={"enable_external_access": False}
        )
        timed_out = threading.Event()

        def _interrupt() -> None:
            timed_out.set()
            conn.interrupt()

        timer = threading.Timer(timeout, _interrupt) if timeout > 0 else None
        if timer is not None:
            timer.daemon = True
        try:
            conn.register(_DATASET_ALIAS, dataset)
            for schema, view in self._view_pairs(table):
                if schema:
                    conn.execute(
                        f"CREATE SCHEMA IF NOT EXISTS {_quote_ident(schema)}"
                    )
                name = _quote_ident(view)
                if schema:
                    name = f"{_quote_ident(schema)}.{name}"
                conn.execute(
                    f"CREATE OR REPLACE VIEW {name} "
                    f"AS SELECT * FROM {_quote_ident(_DATASET_ALIAS)}"
                )
            if timer is not None:
                timer.start()
            try:
                cursor = conn.execute(sqlstr)
                columns = [
                    desc[0] for desc in (cursor.description or [])
                ]
                rows = cursor.fetchmany(limit)
            except duckdb.Error as exc:
                if timed_out.is_set():
                    raise ZhaoyaoError(
                        errmsg=f"HDFS query timed out after {timeout}s",
                        errcode=ErrorCode.QUERY_ERROR,
                        hint="Raise --timeout, or aggregate and filter more"
                    )
                raise ZhaoyaoError(
                    errmsg=self.redact(f"HDFS query failed: {exc}"),
                    errcode=ErrorCode.QUERY_ERROR,
                    hint=(
                        "DuckDB runs the SQL locally over the HDFS files; "
                        "check the columns and the SQL dialect"
                    )
                )
            finally:
                if timer is not None:
                    timer.cancel()
            return columns, [list(row) for row in rows]
        finally:
            conn.close()
