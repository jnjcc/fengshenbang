# -*- coding: utf-8 -*-
"""
CLI for zhaoyaojian, subcommands:
    register      Parse a commented DDL file and store the table in registry
    list          List registered tables
    describe      Show schema, comments and derived fields of one table
    derive        Expand derived fields of one table into SQL expressions
    query         Execute SQL against a registered table
    unregister    Remove a table from the registry
"""
import argparse
from typing import List
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))

from zhaoyaojian import (
    ErrorCode, ZhaoyaoError, make_parser, ParsedDDL, ParsedRegistry,
    OutputFormat, JsonOutput, available_backends, make_backend, mask_connection,
    sqls
)
from zhaoyaojian.derived import DerivedResolver
from zhaoyaojian.output import markdown_escape

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--registry", default=None,
        help="Registry json path, disables layered registry lookup"
    )
    agents = argparse.ArgumentParser(add_help=False)
    agents.add_argument(
        "--all-agents", action="store_true",
        help="Unless set, write to ${YACODE_AGENT_PATH} (if exists) only"
    )

    parser = argparse.ArgumentParser(
        description="SQL querying over tables registered using commented DDL"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    regp = sub.add_parser(
        "register", parents=[common, agents],
        help="Register a table using commented DDL file"
    )
    regp.add_argument("--ddl", required=True, help="Path to the DDL file")
    regp.add_argument(
        "--verify", action="store_true",
        help="Run SELECT ... LIMIT 0 against the backend"
    )
    regp.add_argument(
        "--force", action="store_true",
        help="Overwrite an existing registration."
    )
    regp.set_defaults(func=cmd_register)

    listp = sub.add_parser(
        "list", parents=[common], help="List registered tables"
    )
    listp.add_argument(
        "--format", choices=OutputFormat.choices(), default=OutputFormat.JSON
    )
    listp.set_defaults(func=cmd_list)

    descp = sub.add_parser(
        "describe", parents=[common], help="Describe a registered table"
    )
    descp.add_argument("table")
    descp.add_argument(
        "--format", choices=OutputFormat.choices(), default=OutputFormat.JSON
    )
    descp.set_defaults(func=cmd_describe)

    derp = sub.add_parser(
        "derive", parents=[common],
        help="Expand derived fields (e.g. LTV_7_0 for LTV_{n}_{m}) into SQL"
    )
    derp.add_argument("table")
    derp.add_argument("fields", nargs="+", help="Derived field names")
    derp.add_argument(
        "--format", choices=OutputFormat.choices(), default=OutputFormat.JSON
    )
    derp.set_defaults(func=cmd_derive)

    qryp = sub.add_parser(
        "query", parents=[common], help="Execute SQL against a registered table"
    )
    qryp.add_argument("--table", default=None, help="Table name")
    qryp.add_argument("--sql", default=None, help="SQL statments")
    qryp.add_argument("--file", default=None, help="SQL from a file")
    qryp.add_argument("--connection", default=None, help="DSN or env:VAR")
    qryp.add_argument("--backend", choices=available_backends(), default=None)
    qryp.add_argument("--max-rows", type=int, default=5000, help="Max rows")
    qryp.add_argument(
        "--timeout", type=int, default=60, help="Query timeout in seconds"
    )
    qryp.add_argument(
        "--format", choices=OutputFormat.choices(), default=OutputFormat.JSON
    )
    qryp.add_argument(
        "--show-sql", action="store_true",
        help="Include the executed SQL in the output"
    )
    qryp.set_defaults(func=cmd_query)

    unregp = sub.add_parser(
        "unregister", parents=[common, agents],
        help="Remove a table from the registry"
    )
    unregp.add_argument("table")
    unregp.set_defaults(func=cmd_unregister)

    return parser

def _default_registry(args: argparse.Namespace) -> ParsedRegistry:
    return ParsedRegistry(
        path=args.registry, all_agents=getattr(args, "all_agents", False)
    )

def cmd_register(args: argparse.Namespace) -> int:
    path = Path(args.ddl).expanduser().resolve()
    if not path.is_file():
        raise ZhaoyaoError(
            f"DDL file not found {args.ddl}", errcode=ErrorCode.DDL_ERROR
        )
    ddlstr = path.read_text(encoding="utf-8")
    parsed = make_parser().parse(ddlstr)

    registry = _default_registry(args)
    registry.register(parsed, force=args.force)

    if args.verify:
        backend = make_backend(parsed.connection, parsed.backend)
        table = parsed.name
        sqlstr = f"SELECT * FROM {table} LIMIT 0"
        result = backend.query(
            sqlstr, max_rows=0, timeout=10, table=table,
            columns=[col.name for col in parsed.columns]
        )

    registry.save()

    print(JsonOutput.success({
        "registry": str(registry.path_), "table": parsed.to_dict()
    }))
    return 0

def cmd_list(args: argparse.Namespace) -> int:
    registry = _default_registry(args)
    if args.format == OutputFormat.JSON:
        payload = registry.to_dict()
        print(JsonOutput.success(payload))
    else:
        print(registry.describe(otype=args.format))
    return 0

def cmd_describe(args: argparse.Namespace) -> int:
    registry = _default_registry(args)
    table: ParsedDDL = registry.require(args.table)
    if args.format == OutputFormat.JSON:
        payload = {"table": table.to_dict()}
        print(JsonOutput.success(payload))
    else:
        print(table.describe(otype=args.format))
    return 0

def cmd_derive(args: argparse.Namespace) -> int:
    registry = _default_registry(args)
    table: ParsedDDL = registry.require(args.table)
    resolver = DerivedResolver(
        table.derived, [col.name for col in table.columns]
    )
    fields = [resolver.resolve(name) for name in args.fields]
    if args.format == OutputFormat.JSON:
        print(JsonOutput.success({
            "table": table.name,
            "derived": [
                field.model_dump(include={"name", "expression", "meaning"})
                for field in fields
            ]
        }))
    else:
        lines = [
            "| name | expression | meaning |", "| --- | --- | --- |"
        ]
        for field in fields:
            expr = markdown_escape(" ".join(field.expression.split()))
            meaning = markdown_escape(" ".join(field.meaning.split()))
            lines.append(f"| {field.name} | `{expr}` | {meaning} |")
        print("\n".join(lines))
    return 0

def cmd_query(args: argparse.Namespace) -> int:
    sqlstr = args.sql
    if args.file:
        path = Path(args.file).expanduser()
        if not path.is_file():
            raise ZhaoyaoError(
                errmsg=f"SQL file not found {args.file}",
                errcode=ErrorCode.NOT_EXISTS,
                hint="Check the --file path, or pass the SQL with --sql"
            )
        sqlstr = path.read_text(encoding="utf-8")
        sqlstr = sqls.strip_sql(sqlstr)
    if sqlstr is None:
        raise ZhaoyaoError(
            errmsg="SQL str or file needed", errcode=ErrorCode.NOT_EXISTS,
            hint="Provide --sql or --file"
        )
    registry = _default_registry(args)

    parsed: ParsedDDL | None = None
    if args.table:
        parsed = registry.require(args.table)
    connection = (args.connection or (parsed and parsed.connection))
    backend = (args.backend or (parsed and parsed.backend) or None)
    if backend:
        backend = backend.lower()
    if not connection:
        raise ZhaoyaoError(
            errmsg="No connection to query against",
            errcode=ErrorCode.CONNECTION_ERROR,
            hint="Provide --table <registered> or --connection <dsn|env:VAR>"
        )

    result = make_backend(connection, backend).query(
        sqlstr, max_rows=args.max_rows, timeout=args.timeout,
        table=parsed.name if parsed else "",
        columns=[col.name for col in parsed.columns] if parsed else None
    )
    if args.format == OutputFormat.JSON:
        jsonified = result.to_dict()
        payload = {
            "row_count": len(result.rows),
            "max_rows": args.max_rows,
        }
        payload.update(jsonified)
        if args.show_sql:
            payload["sql"] = sqlstr
        print(JsonOutput.success(payload))
    else:
        print(result.describe(otype=args.format))
        for warning in result.warnings:
            print(f"\n> warning: {warning}")
        if args.show_sql:
            print(f"\n```sql\n{sqlstr}\n```")
    return 0

def cmd_unregister(args: argparse.Namespace) -> int:
    registry = _default_registry(args)
    if registry.unregister(args.table):
        registry.save()
        print(JsonOutput.success(
            {"removed": args.table, "registry": str(registry.path_)}
        ))
        return 0
    else:
        raise ZhaoyaoError(
            errmsg=f"Table {args.table} not registered",
            errcode=ErrorCode.NOT_EXISTS
        )

def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ZhaoyaoError as exc:
        print(JsonOutput.failure(exc.to_dict()))
        return 2
    except KeyboardInterrupt:
        print(JsonOutput.failure({"error_code": ErrorCode.INTERRUPTED}))
        return 130
    except Exception as exc:
        masked = mask_connection(f"internal error {exc}")
        print(JsonOutput.failure({
            "error_code": ErrorCode.INTERNAL_ERROR,
            "message": masked
        }))
        return 1

if __name__ == "__main__":
    sys.exit(main())
