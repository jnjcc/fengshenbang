# -*- coding: utf-8 -*-
"""SQL snippets"""
from typing import Tuple, List
import re
from .errors import ErrorCode, ZhaoyaoError

## clauses after the `CREATE TABLE (...)` body (Doris / ClickHouse / MySQL)
_TAIL_CLAUSE = re.compile(
    r"(?:ENGINE|(?:DUPLICATE|UNIQUE|AGGREGATE|PRIMARY)\s+KEY|"
    r"(?:PARTITION|DISTRIBUTED|ORDER|SAMPLE)\s+BY|ROLLUP|PROPERTIES|SETTINGS|"
    r"TTL|COMMENT|(?:DEFAULT\s+)?(?:CHARSET|CHARACTER\s+SET)|COLLATE|"
    r"AUTO_INCREMENT)\b",
    re.IGNORECASE
)

_QUOTE_CHARS = "'\"`"
_PURE_QUOTES = "'\""

## `<` opens a type argument list only right after these type names
_COMPLEX_TYPE = re.compile(r"\b(?:ARRAY|MAP|STRUCT)\s*$", re.IGNORECASE)

def strip_sql(sqlstr: str) -> str:
    """`sqlstr` without trailing semicolons"""
    sqlstr = sqlstr.strip()
    while sqlstr.endswith(";"):
        sqlstr = sqlstr[:-1].strip()
    return sqlstr

def extract_comment(line: str) -> str | None:
    """extract inline comment in directives"""
    matched = re.match(r"^\s*--\s?(?P<text>.*)$", line)
    return matched.group("text") if matched else None

def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()

def unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2:
        if (name[0] == name[-1]) and (name[0] in "`\""):
            return name[1:-1]
        if (name[0] == "[") and (name[-1] == "]"):
            return name[1:-1]
    return name

def split_tabname(tabname: str) -> List[str]:
    """Split a dotted name on `.` outside quoted identifiers, keeping quotes:
    `db`.`t` -> ["`db`", "`t`"], db . t -> ["db", "t"], `a.b` -> ["`a.b`"]"""
    parts: List[str] = []
    current: List[str] = []
    closer = ""
    for char in tabname:
        if closer:
            ## a doubled quote (`a``b`) closes and reopens, keeping the text
            if char == closer:
                closer = ""
        elif char in "`\"":
            closer = char
        elif char == "[":
            closer = "]"
        elif char == ".":
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    parts.append("".join(current).strip())
    return parts

def normalize(tabname: str) -> str:
    """Registry key form: unquoted parts joined by `.`, lowercased"""
    parts = [unquote(part) for part in split_tabname(tabname.strip())]
    return ".".join(parts).lower()

def parse_quote(sqlstr: str, indx: int) -> Tuple[str, int]:
    """parse quoted text starting from `indx`"""
    quote = sqlstr[indx]
    indx += 1
    parsed: List[str] = []
    sql_len = len(sqlstr)
    while indx < sql_len:
        chr = sqlstr[indx]
        if (chr == "\\") and (indx + 1 < sql_len):
            parsed.append(sqlstr[indx + 1])
            indx += 2
            continue
        if chr == quote:
            if (indx + 1 < sql_len) and (sqlstr[indx + 1] == quote):
                parsed.append(sqlstr[indx + 1])
                indx += 2
                continue
            return "".join(parsed), indx + 1
        parsed.append(chr)
        indx += 1
    raise ZhaoyaoError(
        errmsg="Unterminated string literal in SQL",
        errcode=ErrorCode.SQL_ERROR
    )

def strip_comments(sqlstr: str) -> str:
    """After directives parsed, remove `-- ...` (to end of line) and `/* ... */`
    comments that are outside quoted strings and identifiers. Line breaks are
    kept, and a block comment is replaced by a space so the tokens around it
    stay apart. An unterminated block comment runs to the end of the input."""
    parts: List[str] = []
    begin, indx, sql_len = 0, 0, len(sqlstr)
    while indx < sql_len:
        char = sqlstr[indx]
        if char in _QUOTE_CHARS:
            _, indx = parse_quote(sqlstr, indx)
            continue
        if sqlstr.startswith("--", indx):
            parts.append(sqlstr[begin: indx])
            end = sqlstr.find("\n", indx)
            indx = sql_len if end < 0 else end
            begin = indx
            continue
        if sqlstr.startswith("/*", indx):
            parts.append(sqlstr[begin: indx])
            parts.append(" ")
            end = sqlstr.find("*/", indx + 2)
            indx = sql_len if end < 0 else end + 2
            begin = indx
            continue
        indx += 1
    parts.append(sqlstr[begin:])
    return "".join(parts)

def match_paren(sqlstr: str, open_indx: int) -> int | None:
    depth = 0
    indx = open_indx
    while indx < len(sqlstr):
        chr = sqlstr[indx]
        if chr in _QUOTE_CHARS:
            _, indx = parse_quote(sqlstr, indx)
            continue
        if chr == "(":
            depth += 1
        elif chr == ")":
            depth -= 1
            if depth == 0:
                return indx
        indx += 1
    return None

def split_elements(sqlstr: str) -> List[str]:
    """Split top-level elements of a CREATE TABLE statement body, each of
    which can be a column definition, or a table constraint (or options):

    order_id INT AUTO_INCREMENT PRIMARY KEY,
    amount   DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    status   VARCHAR(20) DEFAULT "active, verified",
    age      INT CHECK (age >= 0 AND age <= 150),
    KEY idx_status (status)
    """
    elements: List[str] = []
    ## `angle` tracks `<...>` of complex types only, e.g. `MAP<STRING, INT>`,
    ## so comparisons such as `CHECK (a < b)` are not taken as brackets
    begin, depth, angle, indx = 0, 0, 0, 0
    while indx < len(sqlstr):
        chr = sqlstr[indx]
        if chr in _QUOTE_CHARS:
            _, indx = parse_quote(sqlstr, indx)
            continue
        if chr == "(":
            depth += 1
        elif chr == ")":
            depth -= 1
        elif chr == "<" and (angle > 0 or _COMPLEX_TYPE.search(sqlstr, 0, indx)):
            angle += 1
        elif (chr == ">") and (angle > 0):
            angle -= 1
        elif (chr == ",") and (depth == 0) and (angle == 0):
            elements.append(sqlstr[begin: indx])
            begin = indx + 1
        indx += 1
    elements.append(sqlstr[begin:])
    return elements

def split_clauses(sqlstr: str) -> List[str]:
    """Split the text after a CREATE TABLE body into top-level clauses, up to
    the first top-level `;`. Text before the first known clause keyword (e.g.
    SQLite `WITHOUT ROWID`) is kept as a clause of its own:

    ENGINE=OLAP DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 4
    -> ["ENGINE=OLAP", "DUPLICATE KEY(`id`)", "DISTRIBUTED BY HASH(`id`) BUCKETS 4"]
    """
    clauses: List[str] = []
    begin, depth, indx, sql_len = 0, 0, 0, len(sqlstr)
    while indx < sql_len:
        chr = sqlstr[indx]
        if chr in _QUOTE_CHARS:
            _, indx = parse_quote(sqlstr, indx)
            continue
        if chr == "(":
            depth += 1
        elif chr == ")":
            depth -= 1
        elif depth == 0:
            if chr == ";":
                break
            prev = sqlstr[indx - 1] if indx else " "
            clause_matched = None
            if not (prev.isalnum() or prev == "_"):
                clause_matched = _TAIL_CLAUSE.match(sqlstr, indx)
            if clause_matched:
                clauses.append(sqlstr[begin: indx])
                begin = indx
                indx = clause_matched.end()
                continue
        indx += 1
    clauses.append(sqlstr[begin: indx])
    return [clause.strip() for clause in clauses if clause.strip()]

def parse_comment(sqlstr: str) -> str:
    indx, sql_len = 0, len(sqlstr)
    while (indx < sql_len) and (sqlstr[indx] in " \t\r\n"):
        indx += 1
    if (indx < sql_len) and (sqlstr[indx] == "="):
        indx += 1
        while (indx < sql_len) and (sqlstr[indx] in " \t\r\n"):
            indx += 1
    if (indx >= sql_len) or (sqlstr[indx] not in _PURE_QUOTES):
        return ""
    value, _ = parse_quote(sqlstr, indx)
    return value
