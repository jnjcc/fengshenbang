# -*- coding: utf-8 -*-
from typing import List, Any
from enum import Enum
from pydantic import BaseModel, Field
from .base import mask_connection
from .output import OutputFormat, json_dumps, markdown_escape

## Native column in the table
class NativeColumn(BaseModel):
    name: str
    type: str
    nullable: bool
    meaning: str
    comment: str

    @property
    def display_meaning(self) -> str:
        """`meaning` and `comment` usually agree; show the longer one
        (`meaning` on a tie)"""
        return max(self.meaning, self.comment, key=len)

    def to_dict(self) -> dict[str, Any]:
        """`model_dump()` with `comment` folded into `meaning`"""
        jsonified = self.model_dump(exclude={"comment"})
        jsonified["meaning"] = self.display_meaning
        return jsonified

    def describe_markdown(self) -> str:
        nullable = "yes" if self.nullable else "no"
        meaning = markdown_escape(self.display_meaning)
        return f"| {self.name} | {self.type} | {nullable} | {meaning} |"

## Derived "column" from the table
class DerivedField(BaseModel):
    name: str = Field(default="", description="Name, `{param}` for templates")
    expression: str = Field(default="", description="SQL expression")
    ## comment: str = Field(default="")
    meaning: str = Field(default="")
    params: List[str] = Field(
        default_factory=list,
        description="Template parameters in the name, e.g. LTV_{n} -> [n]"
    )
    expanded: str = Field(default="", description=(
        "Expression with references to other derived fields expanded, "
        "empty for templates or when there are no references"
    ))

    def describe_markdown(self) -> str:
        ## collapse "\n" before escaping, which turns it into <br>
        expr = markdown_escape(" ".join(self.expression.split()))
        meaning = markdown_escape(" ".join(self.meaning.split()))
        expanded = ""
        if self.expanded:
            expanded = markdown_escape(" ".join(self.expanded.split()))
            expanded = f"`{expanded}`"
        return f"| {self.name} | `{expr}` | {expanded} | {meaning} |"

class DirectiveType(str, Enum):
    DERIVED = "derived"
    NOTE = "note"
    FIELD = "field"
    BACKEND = "backend"
    CONNECTION = "connection"
    DATABASE = "database"
    TABLE = "table"
    DESCRIPTION = "description"
    KEY = "key"

    @classmethod
    def choices(cls) -> List[str]:
        return [member.value for member in cls]

class ParsedDDL(BaseModel):
    key: str = Field(default="", description="Key in registered tables")
    name: str = Field(default="", description="Table name as `database.table`")
    backend: str = Field(
        default="doris",
        description="Database query engine, e.g., doris, sqlite"
    )
    connection: str = Field(default="env:DSN_DORIS_RO", description=(
        "Where to connect. Either a DSN, e.g., doris://user:pass@host:8090/db, "
        "or a literal env:VAR_NAME, to read the DSN from that env variable"
    ))
    database: str = Field(default="", description="Database name, unquoted")
    table: str = Field(default="", description="Table name, unquoted")
    description: str = Field(
        default="", description="Human-readable table description"
    )
    columns: List[NativeColumn] = Field(
        default_factory=list,
        description="List of table columns from the `CREATE TABLE` statment body"
    )
    options: List[str] = Field(
        default_factory=list,
        description="Table-level elements in the DDL body that aren't columns"
    )
    derived: List[DerivedField] = Field(
        default_factory=list,
        description="List of derived metrics from native columns"
    )
    notes: List[str] = Field(
        default_factory=list, description="Free-form caveats"
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal problems collected during parsing"
    )
    path: str = Field(default="", description="Absolute path of the DDL file")

    @classmethod
    def empty(cls):
        return ParsedDDL(backend="", connection="")

    def to_dict(self) -> dict[str, Any]:
        """mask `connection` based on `self.model_dump()`"""
        jsonified = self.model_dump()
        jsonified["connection"] = mask_connection(jsonified["connection"])
        jsonified["columns"] = [col.to_dict() for col in self.columns]
        return jsonified

    def describe(self, otype: OutputFormat) -> str:
        if otype == OutputFormat.JSON:
            jsonified = self.to_dict()
            return json_dumps(jsonified)
        elif otype == OutputFormat.MARKDOWN:
            return self.describe_markdown()

    def describe_markdown(self) -> str:
        lines: List[str] = []
        lines.extend([
            f"# {self.name}\n",
            f"- backend: `{self.backend}`",
            f"- connection: `{mask_connection(self.connection)}`"
        ])

        if self.description:
            lines.append(f"- description: {self.description}")
        if self.path:
            lines.append(f"- path: {self.path}")
        if self.notes:
            lines.extend([f"- note: {note}" for note in self.notes])

        lines.extend([
            "\n## Columns\n",
            "| column | type | nullable | meaning |",
            "| --- | --- | --- | --- |",
        ])
        lines.extend([col.describe_markdown() for col in self.columns])

        if self.derived:
            lines.extend([
                "\n## Derived fields\n",
                "| name | expression | expanded | meaning |",
                "| --- | --- | --- | --- |"
            ])
            lines.extend([df.describe_markdown() for df in self.derived])
            if any(df.params for df in self.derived):
                lines.append(
                    "\n`{param}` in a name marks a template: `derive <table> "
                    "<instance>` (e.g. `LTV_7` for `LTV_{n}`) prints the "
                    "expression with each `{param}` replaced"
                )

        if self.options:
            lines.append("\n## Table constraints / options\n")
            lines.extend([f"- `{opt}`" for opt in self.options])

        if self.warnings:
            lines.append("\n## Registration warnings\n")
            lines.extend([f"- {warn}" for warn in self.warnings])

        return "\n".join(lines)
