---
name: fabao-zhaoyaojian
description: 照妖鉴 - SQL querying over tables registered using DDL configs, with Doris, ClickHouse, SQLite and HDFS backends. Trigger whenever the user asks to query data, inspect a table, run SQL, or register a new table - e.g. "查数据/取数/查表/跑个 SQL/看看这个表有哪些字段/这个字段什么意思", "register this DDL/注册新表/新增一张表", or any request that needs table schemas, field meanings, derived metrics, or SELECT results. Translates the data question into SQL, executes it with Python, and returns JSON or Markdown.
---

# 照妖鉴 (zhaoyaojian)

A query layer over **registered tables**. Tables are described by DDL files (backend, connection, schema, field meanings, derived metrics); SQL is executed as-is through Python against **Doris**, **ClickHouse**, **SQLite** or **HDFS**. Read-only access is enforced by the database credentials, not by parsing SQL in code.

## When to use

- The user asks a data question that should be answered from a database: totals, trends, breakdowns, counts, samples.
- The user asks what a table/field means, what fields exist, or what metrics are predefined.
- The user supplies a DDL and wants it registered ("注册这张表", "把这个 DDL 登记一下").
- The user asks to "run SQL" against a known table and see results.

Do **not** use it to modify data. The skill sends whatever SQL it is given; use a **read-only database account** so the server rejects writes.

## Requirements

- `python3` (3.11+). `sqlite3` is in the standard library.
- `pydantic` (2.6+) - `pip install pydantic`
- `pymysql` — only needed for the Doris backend (`pip install pymysql`).
- `clickhouse_connect` — only needed for the ClickHouse backend (`pip install clickhouse-connect`). It talks to the HTTP interface (8123/8443), not the native 9000 protocol.
- `pyarrow` and `duckdb` — only needed for the HDFS backend (`pip install pyarrow duckdb`). `pyarrow` reads the files over HDFS through libhdfs, which also needs a JVM (`JAVA_HOME`, plus `ARROW_LIBHDFS_DIR` when libhdfs is not on the loader path); `duckdb` runs the SQL locally over what pyarrow read.
- A **read-only database account should be provided** for Doris and ClickHouse. SQLite databases are opened read-only (`mode=ro`) unless the DSN sets `mode=` explicitly. The HDFS backend only reads files.

## Layout

```
<skill>/
├── SKILL.md
├── assets/tables.json          # registered tables (JSON)
├── scripts/cli.py              # CLI entry point
├── scripts/zhaoyaojian/        # DDL parser, registry, backends
├── examples/                   # sample DDL files (Doris / ClickHouse / SQLite / HDFS)
└── references/DDL.md           # full DDL grammar
```

All commands below assume `SKILL=<path to this skill directory>`:

```bash
python3 "$SKILL/scripts/cli.py" <subcommand> ...
```

The registry is layered. Reads merge these files, and a higher layer overrides a lower one:

1. `${YACODE_AGENT_PATH}/fabao/zhaoyaojian/tables.json`
2. `${YACODE_AGENT_HOME}/.fabao/zhaoyaojian/tables.json`
3. `<skill>/assets/tables.json`

`register` / `unregister` write to the highest available layer. With `--all-agents` they skip layer 1 when `${YACODE_AGENT_PATH}` exists. `--registry <path>` uses that single file and turns off layering.

## Workflow A — answer a data question

1. **Discover tables.** `list` shows registered tables, backends and descriptions.
   ```bash
   python3 "$SKILL/scripts/cli.py" list --format md
   ```
2. **Read the schema.** `describe` shows columns (type / nullable / meaning), derived field expressions, table notes, and registration warnings. Use it before writing SQL — never guess column names.
   ```bash
   python3 "$SKILL/scripts/cli.py" describe ugstra.dws_new_user_retention_nd --format md
   ```
3. **Translate the request into one SQL.** Use the documented meanings and derived expressions. Respect notes (partition filters such as `reg_date`, dedup rules such as `COUNT(DISTINCT device_id)`). A derived field with `{param}` in its name is a template, and derived fields may reference each other; get the final SQL expression with `derive` instead of expanding by hand:
   ```bash
   python3 "$SKILL/scripts/cli.py" derive ugstra.dws_new_user_retention_nd LTV_7_0 LTV_growth_30
   ```
4. **Execute it.**
   ```bash
   python3 "$SKILL/scripts/cli.py" query \
     --table ugstra.dws_new_user_retention_nd \
     --sql 'SELECT reg_date, COUNT(DISTINCT device_id) AS users
            FROM ugstra.dws_new_user_retention_nd
            WHERE reg_date BETWEEN "2026-01-01" AND "2026-01-07" AND datediff = 0
            GROUP BY reg_date ORDER BY reg_date' \
     --max-rows 100 --format md
   ```
   `--table` supplies connection + backend from the registration. A query may join several tables from the **same** backend; use `--connection`/`--backend` instead of `--table` when querying unregistered tables.
5. **Report results.** JSON output contains `columns`, `rows` (arrays, in column order), `row_count`, `truncated`, `warnings`, `elapsed_ms`. SQL NULL is `null` in JSON and `NULL` in `--format md`. Always mention `truncated: true` to the user and raise `--max-rows` or tighten the query if needed.

## Workflow B — register a new table

1. **Write a DDL config file** (see `references/DDL.md`). Minimum viable file:
   ```sql
   -- @backend: sqlite
   -- @connection: sqlite:////abs/path/data.db
   CREATE TABLE orders (
     id INTEGER PRIMARY KEY,
     amount REAL COMMENT 'Order amount in USD'
   );
   ```
   - `COMMENT` clauses on columns/tables become field meanings.
   - `-- @field: name: meaning` supplements or overrides a column meaning.
   - `-- @derived: name: <expression> -- <meaning>` declares derived metrics. Only these directives create derived fields — column `COMMENT` text is documentation only. Long expressions use a `<<< ... >>>` block closed by `-- >>> <meaning>`. `{param}` in the name (`LTV_{n}_{m}`) makes a template, and an expression may use other derived fields by name; see `references/DDL.md`.
   - `-- @note:` lines carry query rules (partition filters, metric caveats) and are shown by `describe`.
2. **Register it.**
   ```bash
   python3 "$SKILL/scripts/cli.py" register --ddl ./orders.sql --verify
   ```
   `--verify` checks connectivity with `SELECT * FROM <table> LIMIT 0` before saving. `--force` overwrites an existing key.
3. **Confirm** with `describe <table>` and show the user the registered columns/derived metrics.

## Connections

| Backend | DSN | Notes |
| --- | --- | --- |
| Doris | `doris://user:pass@host:9030/db` (also `mysql://`) | Read-only account expected. Passwords are URL-decoded. |
| ClickHouse | `clickhouse://user:pass@host:8123/db`, `clickhouses://user:pass@host:8443/db` | HTTP interface via `clickhouse_connect`; `?secure=1` and `?database=` are honored. Port defaults: 8123 / 8443. |
| SQLite | `sqlite:////abs/path.db`, `sqlite:///relative.db`, `sqlite://:memory:` | `sqlite:` URLs follow SQLAlchemy: four slashes for an absolute path, three for a relative one. |
| HDFS | `hdfs://[user@]namenode:8020/abs/path`, `hdfs:///abs/path` — schemes `hdfs` and `afs` behave identically | A file, a glob or a directory (scanned recursively). `?format=parquet\|orc\|csv\|tsv\|json\|arrow` overrides the extension-based default; `?partitioning=none` turns off Hive `key=value` partition columns. csv/tsv files are read as headerless by default, with the columns named after the DDL; add `?header=true` when the first row holds the column names. Omitting the host uses the client's `fs.defaultFS`. |
| Any | `env:VAR_NAME` | The DSN is read from the environment at query time; secrets never enter the registry. |

`describe`/`register` mask passwords in their output. Never print `env:VAR` values.

### HDFS specifics

- pyarrow reads the files and DuckDB runs the SQL **locally**, so the whole scan happens on this machine: filter and aggregate hard, keep `--max-rows` low, and prefer a partition directory or a glob over the whole table.
- `hdfs://` or `afs://` reads through libhdfs, which needs a JVM and libhdfs (`JAVA_HOME`, plus `ARROW_LIBHDFS_DIR` when libhdfs is not on the loader path), and the namenode must be reachable from this machine.
- The registered table name is exposed as a DuckDB view, so `db.table`, the bare `table` and the last path segment all resolve.
- Nothing the SQL does can write to HDFS; the dataset is read-only. DuckDB runs with external access disabled, so the SQL cannot read or write local files (`COPY ... TO`, `read_parquet('/local/...')`), `ATTACH` databases or install extensions.
- Globs (`*`, `?`, `[...]`, `{a,b}`) match within one path segment; a glob that matches directories reads every file below them. Files and dirs starting with `_` or `.` (`_SUCCESS`, `_temporary/`) are skipped.
- csv/tsv files are headerless unless the DSN sets `?header=true`. For headerless files the file columns are named by the registered DDL columns **by position** (partition columns such as `dt` left out), else `f0, f1, ...` (e.g. `--connection` queries without `--table`). The DDL must list the file columns in file order; a wrong count fails, a wrong order silently mislabels data.

## Output contract

- Success: `{"ok": true, "columns": [...], "rows": [[...]], "row_count": N, "truncated": bool, "elapsed_ms": N, "warnings": [...]}`.
- Failure: `{"ok": false, "error_code": "...", "message": "...", "hint": "..."}` with exit code `2`.
- Error codes: `DDL_ERROR`, `QUERY_ERROR`, `PACKAGE_MISSING`, `CONNECTION_ERROR`, `SQL_ERROR`, `KEY_EXISTS`, `NOT_EXISTS`, `INTERRUPTED`, `INTERNAL_ERROR`.

When `query` fails, read `hint`, fix the SQL or DDL, and retry.

## Rules

- Prefer `describe` over guessing columns; prefer registered `--table` over raw `--connection`.
- A query touches one backend at a time. Cross-backend joins must be done by pulling aggregates and combining them outside SQL.
- If a needed table is not registered, ask the user for its DDL (or a `DESCRIBE`/`SHOW CREATE TABLE` output) and register it first.
- Keep result sets small (`--max-rows`, aggregates, filters) and state truncation explicitly.
- Never embed credentials in SQL, DDL files, or the registry; use `env:VAR`.
