# -*- coding: utf-8 -*-
"""
Derived fields with parameters, and derived fields built on other ones:

-- @derived: LTV_{n}_{m}: <<<
--     sum(if(datediff between {m} and {n}, advert_rev, 0)) /
--         count(distinct device_id)
-- >>> -- Revenue per user from day {m} to day {n}
-- @derived: LTV_ratio_{n}: LTV_{n}_0 / LTV_0_0

- A `{param}` in the name makes the field a template. In an instance name such
  as `LTV_7_0`, each param matches a non-negative integer, which replaces
  `{param}` in the expression and the meaning.
- An identifier in an expression that names another derived field, or an
  instance of a template, is replaced by that field's expanded expression,
  wrapped in parens unless it is atomic. Native columns win over derived
  fields of the same name; text in quotes and function names are left alone.
- A plain name wins over a template instance of the same name; among
  templates, the first defined one matching the name wins.
"""
import re
from typing import Iterable, List, Tuple
from enum import Enum

from .types import DerivedField
from .errors import ErrorCode, ZhaoyaoError
from . import sqls

class DerivedRegexType(Enum):
    ## LTVn, or LTV_{n}
    NAME = re.compile(r"^[A-Za-z_](?:[\w.]|\{[A-Za-z_]\w*\})*$")
    ## }{, or }7
    AMBIGUOUS = re.compile(r"\}(?=\{|\d)")
    ## templated params
    PARAMS = re.compile(r"\{(?P<param>[A-Za-z_]\w*)\}")
    WORD = re.compile(r"[\w.$]+")
    INDENT = re.compile(r"[A-Za-z_][\w.$]*")
    ATOMIC = re.compile(r"^(?:[A-Za-z_][\w.$]*|\d+(?:\.\d+)?)$")
    ## sum(, etc
    CALL = re.compile(r"^[A-Za-z_][\w.$]*\s*\(")

_QUOTES = "'\"`"
## guards against references that double the expression at every level
_MAX_EXPANDED = 100_000

class DerivedResolver:
    """Expands derived fields of one table into SQL expressions over its
    native columns"""
    def __init__(
        self, derived: Iterable[DerivedField], columns: Iterable[str] = ()
    ) -> None:
        self._plain: dict[str, DerivedField] = {}
        self._templates: List[Tuple[re.Pattern, DerivedField]] = []
        for field in derived:
            if self.template_params(field.name):
                self._templates.append((self._template_regex(field.name), field))
            else:
                self._plain[field.name] = field
        self._columns = {column.lower() for column in columns}

    @classmethod
    def template_params(cls, name: str) -> List[str]:
        """`LTV_{n}_{m}` -> ["n", "m"], `total_amount` -> []"""
        return [
            matched.group("param")
            for matched in DerivedRegexType.PARAMS.value.finditer(name)
        ]

    @classmethod
    def check_name(cls, name: str) -> str | None:
        """Why `name` is not a valid derived field name, None when it is valid"""
        if not DerivedRegexType.NAME.value.match(name):
            return f"Invalid derived field name {name}"
        if DerivedRegexType.AMBIGUOUS.value.search(name):
            return (
                f"Ambiguous derived field name {name}: a `{{param}}` must not "
                "be followed by another `{param}` or a digit"
            )
        params = cls.template_params(name)
        if len(params) != len(set(params)):
            return f"Duplicate parameter in derived field name {name}"
        return None

    @classmethod
    def substitute(cls, text: str, values: dict[str, str]) -> str:
        """Replace `{param}` in `text` for the params in `values` only, so other
        braces (e.g. ClickHouse map literals) stay as they are"""
        if not values:
            return text
        return DerivedRegexType.PARAMS.value.sub(
            lambda matched: values.get(matched.group("param"), matched.group(0)),
            text
        )

    def _template_regex(self, name: str) -> re.Pattern:
        parts: List[str] = []
        begin = 0
        for matched in DerivedRegexType.PARAMS.value.finditer(name):
            parts.append(re.escape(name[begin: matched.start()]))
            parts.append(rf"(?P<{matched.group('param')}>\d+)")
            begin = matched.end()
        parts.append(re.escape(name[begin:]))
        return re.compile("".join(parts))

    def _is_call(self, expr: str, indx: int) -> bool:
        """Whether the identifier ending at `indx` is a function name"""
        while (indx < len(expr)) and expr[indx].isspace():
            indx += 1
        return (indx < len(expr)) and (expr[indx] == "(")

    def _parenthesize(self, expr: str) -> str:
        """Wrap `expr` in parens to keep operator precedence, unless atomic"""
        expr = expr.strip()
        if DerivedRegexType.ATOMIC.value.match(expr):
            return expr
        if expr.startswith("(") or DerivedRegexType.CALL.value.match(expr):
            try:
                close_indx = sqls.match_paren(expr, expr.index("("))
            except ZhaoyaoError: ## unterminated string literal
                close_indx = None
            if close_indx == len(expr) - 1:
                return expr
        return f"({expr})"

    def lookup(self, name: str) -> Tuple[DerivedField, dict[str, str]] | None:
        """The derived field `name` refers to, and its parameter values"""
        field = self._plain.get(name, None)
        if field is not None:
            return field, {}
        for regex, field in self._templates:
            matched = regex.fullmatch(name)
            if matched:
                values = {
                    key: str(int(value))
                    for key, value in matched.groupdict().items()
                }
                return field, values
        return None

    def resolve(self, name: str) -> DerivedField:
        """`name` (plain, or a template instance such as `LTV_7_0`) as a
        concrete field with references expanded"""
        found = self.lookup(name)
        if found is None:
            raise ZhaoyaoError(
                errmsg=f"Unknown derived field {name}",
                errcode=ErrorCode.NOT_EXISTS,
                hint=(
                    "Run `describe <table>` for the derived fields; a template "
                    "such as `LTV_{n}` is expanded by an instance name "
                    "such as `LTV_7`"
                )
            )
        field, values = found
        return self._instantiate(field, name, values, [])

    def check(self, field: DerivedField) -> str:
        """Expand `field` to detect circular references, raising DDL_ERROR.
        Returns the expanded expression of a plain field when it references
        other derived fields, "" otherwise"""
        params = self.template_params(field.name)
        values = {param: "0" for param in params}
        name = self.substitute(field.name, values)
        resolved = self._instantiate(field, name, values, [])
        if params or (resolved.expression == field.expression):
            return ""
        return resolved.expression

    def _instantiate(
        self, field: DerivedField, name: str, values: dict[str, str],
        stack: List[str]
    ) -> DerivedField:
        expr = self._expand(
            self.substitute(field.expression, values), stack + [name]
        )
        return DerivedField(
            name=name, expression=expr,
            meaning=self.substitute(field.meaning, values)
        )

    def _expand(self, expr: str, stack: List[str]) -> str:
        parts: List[str] = []
        begin, indx = 0, 0
        while indx < len(expr):
            if expr[indx] in _QUOTES:
                try:
                    _, indx = sqls.parse_quote(expr, indx)
                except ZhaoyaoError: ## unterminated literal, keep the rest
                    break
                continue
            word = DerivedRegexType.WORD.value.match(expr, indx)
            if not word:
                indx += 1
                continue
            token, end = word.group(0), word.end()
            if (DerivedRegexType.INDENT.value.fullmatch(token) and
                    (token.lower() not in self._columns) and
                    (not self._is_call(expr, end))):
                found = self.lookup(token)
                if found is not None:
                    if token in stack:
                        chain = " -> ".join(stack + [token])
                        raise ZhaoyaoError(
                            errmsg=f"Circular reference in derived fields: {chain}",
                            errcode=ErrorCode.DDL_ERROR,
                            hint="A derived field must not reference itself, "
                            "directly or through other derived fields"
                        )
                    field, values = found
                    resolved = self._instantiate(field, token, values, stack)
                    parts.append(expr[begin: indx])
                    parts.append(self._parenthesize(resolved.expression))
                    begin = end
            indx = end
        parts.append(expr[begin:])
        expanded = "".join(parts)
        if len(expanded) > _MAX_EXPANDED:
            raise ZhaoyaoError(
                errmsg=f"Derived field {stack[0]} expands to over "
                f"{_MAX_EXPANDED} characters",
                errcode=ErrorCode.DDL_ERROR,
                hint="Reduce repeated references between derived fields"
            )
        return expanded
