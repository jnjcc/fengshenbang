# -*- coding: utf-8 -*-
"""
Commented DDL (Data Definition Language) supporting custom directives in
SQL comments, such as:
-- @backend: doris
-- @connection: env:DSN_DORIS_RO
-- @database: overwrite database name
-- @table: overwrite table name
-- @description: table description
-- @note: always filter on event_day
-- @field: field meanings
-- @derived: derived fields from existing columns of database, or from other
   derived fields; `{param}` in the name makes a template (`LTV_{n}_{m}`)
-- @key: registry key override (default `database.table`)

Since the DDL is relatively simple, we use regular expressions for parsing
instead of parser packages like Lark
"""
import re
from typing import Any, List, Tuple
import textwrap
from enum import Enum
from .types import DirectiveType, NativeColumn, DerivedField, ParsedDDL
from .errors import ErrorCode, ZhaoyaoError
from .base import infer_backend, available_backends, has_password
from .derived import DerivedResolver
from . import backends ## noqa: F401, registers the backends for infer_backend
from . import hdfs ## noqa: F401, registers the HDFS backend for infer_backend
from . import sqls

class RegexType(Enum):
    ## matches "-- @key: value" using named capturing group
    DIRECTIVES = re.compile(
        r"^\s*--\s*@(?P<key>[A-Za-z_][\w-]*)\s*:?\s*(?P<value>.*?)\s*$"
    )
    ## -- @derived: count = sum(1) -- meaning
    DERIVED_MEANING = re.compile(
        r"\s+--\s*(?P<meaning>.*)$", re.DOTALL
    )
    CREATE = re.compile(
        ## create or replace temporary table
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMPORARY\s+|TEMP\s+)?TABLE\s+"
        ## if not exists
        r"(?:IF\s+NOT\s+EXISTS\s+)?"
        ## `user_info` | "user_info" | user_info (
        r"(?P<name>`[^`]+`|\"[^\"]+\"|[^\s(]+?)\s*\(",
        re.IGNORECASE
    )
    ## `age`, "age", [age], age$1
    COLUMN_NAME = re.compile(
        r"^\s*(?P<name>`[^`]+`|\"[^\"]+\"|\[[^\]]+\]|[A-Za-z_][\w$]*)"
    )
    ## column_name column_type column_options (usually constraints)
    ## `CHARACTER` alone is a type (`CHARACTER VARYING(20)`), not an option;
    ## CODEC / TTL / MATERIALIZED / ALIAS / EPHEMERAL are ClickHouse's
    COLUMN_OPTIONS = re.compile(
        r"(?<=\s)" ## positive lookbehind assertion
        r"(?:NOT|NULL|DEFAULT|COMMENT|PRIMARY|AUTO_INCREMENT|AUTOINCREMENT|"
        r"UNIQUE|REFERENCES|CHECK|COLLATE|CHARACTER\s+SET|CHARSET|GENERATED|"
        r"CONSTRAINT|CODEC|TTL|MATERIALIZED|ALIAS|EPHEMERAL)\b",
        re.IGNORECASE
    )
    NULLABLE = re.compile(
        r"(?:\bNOT\s+NULL\b)|(?:\bPRIMARY\s+KEY\b)",
        re.IGNORECASE
    )
    COMMENT = re.compile(r"\bCOMMENT\b", re.IGNORECASE)
    ## Table-level elements of the body, told apart from columns by structure
    ## rather than the first word, so unquoted columns named `key`, `index`
    ## or `partition` stay columns. An unquoted index name needs a space
    ## before `(`, otherwise `key VARCHAR(10)` would look like an index.
    TABLE_ELEMENT = re.compile(
        r"\s*(?:"
        r"PRIMARY\s+KEY\b|FOREIGN\s+KEY\b|UNIQUE\b|CONSTRAINT\b|CHECK\s*\(|"
        r"(?:(?:FULLTEXT|SPATIAL)\s+)?(?:KEY|INDEX)"
        r"(?:\s*\(|\s+(?:`[^`]+`|\"[^\"]+\")\s*\(|\s+[^\s(]+\s+\()|"
        ## ClickHouse: INDEX name expr TYPE minmax [GRANULARITY n]
        r"INDEX\s+\S+\s+[\s\S]*\bTYPE\s+\S+(?:\s+GRANULARITY\s+\d+)?\s*$|"
        r"PROJECTION\s+\S+?\s*\("
        r")",
        re.IGNORECASE
    )

class DDLParser:
    def __init__(self):
        self.reset()

    def reset(self):
        self._parsed = ParsedDDL.empty()

    def match(self, line: str, rtype: RegexType) -> Any:
        return rtype.value.match(line)

    def search(self, line: str, rtype: RegexType) -> Any:
        return rtype.value.search(line)

    def parse(self, ddlstr: str) -> ParsedDDL:
        self.reset()
        lines = ddlstr.splitlines()
        ddls, column_meanings = self.parse_directives(lines)
        database, table, description = self.parse_create(ddls)

        ## overwrite table headers, priority: directives > create_table
        created = {
            "database": database, "table": table, "description": description
        }
        for key in created.keys():
            if not created[key]:
                continue
            directive = getattr(self._parsed, key, None)
            if directive:
                self._parsed.warnings.append(
                    f"{key} `{created[key]}` overwritten by directive to `{directive}`"
                )
            else:
                setattr(self._parsed, key, created[key])
        if (not self._parsed.backend) and self._parsed.connection:
            self._parsed.backend = self._infer_backend(self._parsed.connection)
        if self._parsed.database:
            self._parsed.name = f"{self._parsed.database}.{self._parsed.table}"
        else:
            self._parsed.name = self._parsed.table
        ## `-- @key:` directive takes priority over `database.table`
        self._parsed.key = sqls.normalize(self._parsed.key or self._parsed.name)
        ## fill up column meanings
        if column_meanings:
            columns = {col.name.lower(): col for col in self._parsed.columns}
            for name, meaning in column_meanings.items():
                column = columns.get(name.lower(), None)
                if column is None:
                    self._parsed.warnings.append(
                        f"`@field {name}` refers to an unknown column, ignored"
                    )
                    continue
                column.meaning = meaning
        self.check_derived()

        ## validation check: attr_name -> [errmsg, hint]
        errors = {
            "table": [
                "DDL does not define a table name",
                "Add a `CREATE TABLE` statement or `-- @table: <name>` directive"
            ],
            "connection": [
                "DDL does not define a connection",
                "Add a `-- @connection: <dsn>` directive (e.g. `env:DSN_DORIS`)"
            ],
            "backend": [
                "DDL dose not define a backend",
                "Add a `-- @backend: doris|clickhouse|sqlite` directive. "
                "The backend is inferred only from a DSN with a known scheme; "
                "an `env:VAR` connection needs VAR set at registration"
            ]
        }
        for key, msg in errors.items():
            if not getattr(self._parsed, key, None):
                raise ZhaoyaoError(
                    errmsg=msg[0], hint=msg[1], errcode=ErrorCode.DDL_ERROR
                )
        self._parsed.backend = self._parsed.backend.lower()
        backends = available_backends()
        if self._parsed.backend not in backends:
            raise ZhaoyaoError(
                errmsg=f"Unsupported backend `{self._parsed.backend}`",
                errcode=ErrorCode.DDL_ERROR,
                hint=f"Set `-- @backend:` to one of: {', '.join(backends)}"
            )
        if has_password(self._parsed.connection):
            self._parsed.warnings.append(
                "`@connection` contains a plaintext password, which is stored "
                "in the registry as is; use `-- @connection: env:VAR` instead"
            )
        return self._parsed

    def parse_directives(
        self, lines: List[str]
    ) -> Tuple[List[str], dict[str, str]]:
        """parse directives in comments, return (DDL, column_meanigs)"""
        dedup_derived: dict[str, int] = {}

        ddls: List[str] = []
        column_meanings: dict[str, str] = {}
        indx = 0
        while indx < len(lines):
            raw = lines[indx]
            directive_matched = self.match(raw, RegexType.DIRECTIVES)
            if not directive_matched:
                ddls.append(raw)
                indx += 1
                continue
            key = directive_matched.group("key").lower()
            value = directive_matched.group("value").strip()

            if key == DirectiveType.DERIVED:
                indx = self.parse_derived(value, lines, indx, dedup_derived)
            elif key == DirectiveType.NOTE:
                if value:
                    self._parsed.notes.append(value)
            elif key == DirectiveType.FIELD:
                name, sep, meaning = value.partition(":")
                if (not sep) or (not name.strip()):
                    self._parsed.warnings.append(
                        f"Ignored malformed `@field` directive: {raw.strip()}"
                    )
                else:
                    name = name.strip().strip("`\"")
                    column_meanings[name] = meaning.strip()
            elif key == DirectiveType.TABLE:
                ## -- @table: table | db.table | `db`.`table`
                ## split before unquoting, so `db`.`t` keeps both parts intact
                parts = [sqls.unquote(prt) for prt in sqls.split_tabname(value)]
                if len(parts) >= 2:
                    self._directive_overwrite("database", parts[-2])
                self._directive_overwrite("table", parts[-1])
            elif key in DirectiveType.choices():
                self._directive_overwrite(key, value)
            else:
                self._parsed.warnings.append(
                    f"Unknown directive `@{key}` ignored"
                )

            indx += 1
        return ddls, column_meanings

    def _infer_backend(self, connection: str) -> str:
        """Backend from the connection scheme, or "" when it can't be told
        (unknown scheme, or `env:VAR` with VAR unset)"""
        try:
            backend = infer_backend(connection)
        except ZhaoyaoError:
            return ""
        if backend:
            self._parsed.warnings.append(
                f"`@backend` omitted, inferred as {backend} from the connection"
            )
        return backend or ""

    def _directive_overwrite(self, key: str, value: str) -> None:
        if getattr(self._parsed, key, None):
            self._parsed.warnings.append(
                f"Duplicate `@{key}` directive, using the last value"
            )
        setattr(self._parsed, key, value)

    def parse_derived(
        self, value: str, lines: List[str], indx: int, dedup: dict[str, int]
    ) -> int:
        """Parsing: [-- @derived: ]name: expr; or [-- @derived: ]name: <<<...>>>

        Returns: the last index _within_ the derived block
        """
        raw = lines[indx].strip()
        name, sep, rest = value.partition(":")
        name = name.strip()
        if (not sep) or (not name):
            self._parsed.warnings.append(
                f"Ignored malformed `@derived` directive: {raw.strip()}"
            )
            return indx
        invalid = DerivedResolver.check_name(name)
        if invalid:
            self._parsed.warnings.append(invalid)
            return indx
        ## -- @derived: name: <<< ... >>> block
        if value.endswith("<<<"):
            expr, meaning, indx = self.parse_derived_block(
                lines, indx + 1, raw.strip()
            )
        else:
            expr, meaning = rest.strip(), ""
            meaning_matched = self.search(rest, RegexType.DERIVED_MEANING)
            if meaning_matched:
                meaning = meaning_matched.group("meaning").strip()
                expr = rest[:meaning_matched.start()].strip()
        if not expr:
            self._parsed.warnings.append(
                f"Derived field {name} has an empty expression"
            )
            return indx
        params = DerivedResolver.template_params(name)
        for param in params:
            if f"{{{param}}}" not in expr:
                self._parsed.warnings.append(
                    f"Parameter `{{{param}}}` of derived field {name} is "
                    "not used in its expression"
                )
        derived = DerivedField(
            name=name, expression=expr, meaning=meaning, params=params
        )
        dedup_indx = dedup.get(name, None)
        if dedup_indx is not None:
            self._parsed.warnings.append(
                f"Derived field {name} overwritten by later directive"
            )
            self._parsed.derived[dedup_indx] = derived
        else:
            dedup[name] = len(self._parsed.derived)
            self._parsed.derived.append(derived)
        return indx

    def check_derived(self) -> None:
        """After columns are parsed: warn about derived fields shadowed by
        columns, raise on circular references, and fill `expanded`"""
        columns = {col.name.lower() for col in self._parsed.columns}
        for derived in self._parsed.derived:
            if derived.name.lower() in columns:
                self._parsed.warnings.append(
                    f"Derived field {derived.name} has the name of a column; "
                    "references to it in other derived fields mean the column"
                )
        resolver = DerivedResolver(self._parsed.derived, columns)
        for derived in self._parsed.derived:
            derived.expanded = resolver.check(derived)

    def parse_derived_block(
        self, lines: List[str], indx: int, lhs: str
    ) -> Tuple[str, str, int]:
        """Read a ``<<<...>>>`` block, returns (expr, meaning, last_indx), where
        `last_indx` is the index of ``>>>`` line
        """
        exprs: List[str] = []
        while indx < len(lines):
            text = sqls.extract_comment(lines[indx])
            if text is None:
                if not lines[indx].strip():
                    exprs.append("")
                    indx += 1
                    continue
                raise ZhaoyaoError(
                    errmsg="`@derived` block must contain only `--` comments",
                    hint=f"Opened by {lhs}", errcode=ErrorCode.DDL_ERROR
                )
            stripped = text.strip()
            if stripped.startswith(">>>"):
                expr = textwrap.dedent("\n".join(exprs)).strip()
                meaning = stripped[3:].strip().lstrip("-:").strip()
                return expr, meaning, indx
            exprs.append(text.rstrip())
            indx += 1
        raise ZhaoyaoError(
            errmsg="Unclosed `@derived` block: expecting `-- >>>`",
            hint=f"Opened by {lhs}", errcode=ErrorCode.DDL_ERROR
        )

    def parse_create(self, lines: List[str]) -> Tuple[str, str, str]:
        """Returns `table`, `name`, `description` to merge with directives"""
        sqlstr = sqls.strip_comments("\n".join(lines))
        create_matched = self.search(sqlstr, RegexType.CREATE)
        if not create_matched:
            raise ZhaoyaoError(
                errmsg="No `CREATE TABLE` statement in DDL",
                hint="The file must contain a `CREATE TABLE` statement",
                errcode=ErrorCode.DDL_ERROR
            )
        raw_name = create_matched.group("name").strip()
        parts = [sqls.unquote(prt) for prt in sqls.split_tabname(raw_name)]
        if len(parts) >= 2:
            database, table = parts[-2], parts[-1]
        else:
            database, table = "", parts[0]
        open_indx = create_matched.end() - 1
        close_indx = sqls.match_paren(sqlstr, open_indx)
        if close_indx is None:
            raise ZhaoyaoError(
                errmsg="Unclosed paren in the CREATE TABLE statement",
                errcode=ErrorCode.DDL_ERROR
            )
        body = sqlstr[open_indx + 1: close_indx]
        tail = sqlstr[close_indx + 1: ]
        for element in sqls.split_elements(body):
            element = element.strip()
            if not element:
                continue
            if self.match(element, RegexType.TABLE_ELEMENT):
                self._parsed.options.append(sqls.collapse_ws(element))
                continue
            column = self.parse_column(element)
            if column:
                self._parsed.columns.append(column)
        ## ENGINE / DUPLICATE KEY / PARTITION BY / DISTRIBUTED BY / ORDER BY
        ## follow the body; the table COMMENT is one of these clauses
        table_comment = ""
        for clause in sqls.split_clauses(tail):
            comment_matched = self.match(clause, RegexType.COMMENT)
            if comment_matched:
                if not table_comment:
                    table_comment = sqls.parse_comment(
                        clause[comment_matched.end():]
                    )
                continue
            self._parsed.options.append(sqls.collapse_ws(clause))
        return database, table, table_comment

    def parse_column(self, element: str) -> NativeColumn | None:
        """Parse one element of a CREATE TABLE statement body,
        as a column definition"""
        cname_matched = self.match(element, RegexType.COLUMN_NAME)
        if not cname_matched:
            self._parsed.warnings.append(
                f"Could not parse column definition: {element}"
            )
            return None
        name = sqls.unquote(cname_matched.group("name"))
        rest = element[cname_matched.end(): ]
        ## amount DECIMAL(10, 2) NOT NULL DEFAULT 0.00
        options_matched = self.search(rest, RegexType.COLUMN_OPTIONS)
        if options_matched:
            indx = options_matched.start()
            ## type_text = "DECIMAL (10, 2)"
            type_text = rest[:indx].strip()
            options_text = rest[indx:]
        else:
            type_text = rest.strip()
            options_text = ""
        type_text = sqls.collapse_ws(type_text)
        comment = self.parse_comment(options_text)
        meaning = comment.strip().strip(";, ").strip()
        nullable = not self.search(options_text, RegexType.NULLABLE)
        return NativeColumn(
            name=name, type=type_text, nullable=nullable,
            comment=comment, meaning=meaning
        )

    def parse_comment(self, options: str) -> str:
        if not options:
            return ""
        comment_matched = self.search(options, RegexType.COMMENT)
        if not comment_matched:
            return ""
        return sqls.parse_comment(options[comment_matched.end():])

def make_parser() -> DDLParser:
    return DDLParser()
