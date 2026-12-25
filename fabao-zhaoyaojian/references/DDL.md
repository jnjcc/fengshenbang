# DDL config format

A DDL config is a UTF-8 `.sql` file with two parts:

1. **Header directives** — lines of the form `-- @key: value`, anywhere in the file (they are stripped before parsing).
2. **A `CREATE TABLE` statement** — the table name, schema, types, and `COMMENT` clauses.

Registration parses the file locally (no database connection needed unless `--verify` is used).

## Header directives

| Directive | Repeatable | Meaning |
| --- | --- | --- |
| `@backend` | no | `doris`, `clickhouse`, `sqlite`, `hdfs`, etc. Inferred from the connection scheme when omitted (with a registration warning). An `env:VAR` connection can only be inferred if `VAR` is set when registering; otherwise write `@backend` explicitly. |
| `@connection` | no | DSN or `env:VAR`. Required. |
| `@database` | no | Overrides the database/schema parsed from the table name. |
| `@table` | no | Overrides the table name; `db.table` is accepted. |
| `@description` | no | Table description. Falls back to the DDL table `COMMENT`. |
| `@note` | yes | Query rule shown by `describe` (partition filters, metric caveats, ...). |
| `@field` | yes | `-- @field: <column>: <meaning>` supplements or overrides a column meaning. |
| `@derived` | yes | `-- @derived: <name>: <sql expression>` (optionally `-- <meaning>`). `{param}` in the name makes a template; the expression may use other derived fields. |
| `@key` | no | Registry key override (default `database.table`, lowercased). |

### Connections

| Form | Example | Resolution |
| --- | --- | --- |
| Doris URL | `doris://user:pass@host:9030/db` | MySQL protocol; `mysql://` also accepted. |
| ClickHouse URL | `clickhouse://user:pass@host:8123/db`, `clickhouses://user:pass@host:8443/db` | HTTP interface via `clickhouse_connect`. Port defaults 8123 / 8443; `?secure=1`, `?database=` honored. |
| SQLite URL | `sqlite:////abs/path.db`, `sqlite:///relative.db`, `sqlite://:memory:` | `sqlite:` URLs follow SQLAlchemy: four slashes for an absolute path, three for a relative one. |
| HDFS URL | `hdfs://namenode:8020/user/ugstra/events`, `hdfs:///user/ugstra/events/dt=2026-12-01`, `hdfs://namenode:8020/user/ugstra/events/*.parquet` | pyarrow reads the path (file, glob or directory) over HDFS through libhdfs; DuckDB runs the SQL locally. Port defaults to the Hadoop default; no host uses the client's `fs.defaultFS`. |
| Environment | `env:DSN_DORIS_RO` | Expanded at query time; never stored resolved. |

Passwords in URLs are URL-decoded. `list`/`describe`/`register` mask them as `user:***`.

## Column comments -> field meaning

`COMMENT '...'` on a column becomes that column's **meaning**. The raw comment is kept as well.

```sql
`reg_date` date NOT NULL COMMENT 'User acquisition date'
```

`-- @field` can add or correct a meaning without touching the DDL:

```sql
-- @field: status: paid / refunded / pending
```

Unknown `@field` names produce a registration warning instead of failing.

## Derived fields

A derived field is a named SQL expression over the table's columns — a metric definition the agent can reuse when translating a question into SQL (`total_amount` -> `sum(amount)`).

### Single-line

```sql
-- @derived: total_amount: sum(amount) -- Total amount in USD
```

Format: `-- @derived: <name>: <expression> [-- <meaning>]`.

- Names must match `[A-Za-z_][\w.]*`, with optional `{param}` parts (see below).
- Duplicate names: the last definition wins and a warning is recorded.
- Expressions may contain `(`, `)`, `,`, quotes. Avoid ` -- ` inside an expression (it starts the meaning).
- Derived expressions are **not** evaluated by the skill; they are text expanded into SQL by `derive`, or used as documentation to write SQL.

### Block form (long expressions)

When an expression does not fit on one line, put it between `<<<` and `>>>`; the meaning follows `>>>`:

```sql
-- @derived: paid_amount: <<<
--   sum(
--     case
--       when status = 'paid' then amount
--       else 0
--     end
--   )
-- >>> Total amount of paid orders
```

- Every line inside the block must be a `--` comment line (blank lines are allowed).
- Comment markers and common leading indentation are stripped; newlines are preserved in the stored expression.
- The block must be closed with `-- >>>`.

`describe --format md` renders multi-line expressions on one line; JSON keeps the original newlines.

### Parameters (templates)

A `{param}` in the name makes the field a template. An instance name supplies each parameter as a non-negative integer, which replaces `{param}` in the expression and the meaning:

```sql
-- @derived: LTV_{n}_{m}: <<<
--     sum(if(datediff between {m} and {n}, advert_rev + member_rev, 0)) /
--         count(distinct device_id)
-- >>> -- Revenue per user from day {m} to day {n}
```

`LTV_7_0` expands to `sum(if(datediff between 0 and 7, ...)) / count(distinct device_id)`.

- A `{param}` must not be directly followed by another `{param}` or a digit (`LTV_{n}{m}`, `LTV_{n}7`), since the instance name could not be split back into values. Such names are ignored with a warning.
- A parameter missing from the expression produces a warning.
- Only `{param}` names from the field name are replaced, so other braces (e.g. ClickHouse map literals) stay as written.
- When a plain field and a template instance share a name (`LTV_7` and `LTV_{n}`), the plain field wins.

### References between derived fields

An expression may use other derived fields, or template instances, by name. They are expanded recursively, and wrapped in parens unless atomic, to keep operator precedence:

```sql
-- @derived: revenue: advert_rev + member_rev
-- @derived: users: count(distinct device_id)
-- @derived: LTV_{n}: sum(if(datediff <= {n}, revenue, 0)) / users
-- @derived: LTV_growth_{n}: LTV_{n} / LTV_0
```

`LTV_growth_30` -> `(sum(if(datediff <= 30, (advert_rev + member_rev), 0)) / count(distinct device_id)) / (sum(if(datediff <= 0, ...)) / ...)`.

- Native columns win over derived fields of the same name (with a registration warning). Text in quotes and function names (`total(x)`) are not expanded.
- Definition order does not matter.
- Circular references (`a: b + 1`, `b: a * 2`) fail registration with `DDL_ERROR`.
- `describe` shows the expanded expression of plain fields that reference others in `expanded`. For a template, run `derive`:

```bash
python3 "$SKILL/scripts/cli.py" derive <table> LTV_7_0 LTV_growth_30 --format md
```

## What the parser extracts

- Table name (`catalog.db.table` / `db.table` / `table`; backticks and quotes understood).
- Column name, type text (e.g. `varchar(64)`, `decimal(10,2)`, `bigint`), nullability (`NOT NULL`), raw `COMMENT`.
- Table `COMMENT` (used as the description).
- Table-level constraints/options — kept for display in `options`, not interpreted:
  - inside the body: `PRIMARY KEY (...)`, `UNIQUE ...`, `CONSTRAINT ...`, `CHECK (...)`, `KEY|INDEX name (...)`, ClickHouse `INDEX name expr TYPE ...` and `PROJECTION`;
  - after the body: `ENGINE`, `DUPLICATE|UNIQUE|AGGREGATE|PRIMARY KEY`, `PARTITION BY`, `DISTRIBUTED BY`, `ORDER BY`, `SAMPLE BY`, `TTL`, `SETTINGS`, `PROPERTIES`, ... up to the first `;`.
- `@note`, `@field`, `@derived`, warnings.

Parsing is tolerant of MySQL/Doris DDL extras (`ENGINE=OLAP`, `DUPLICATE KEY`, `COLLATE`, `DEFAULT`, `AUTO_INCREMENT`, ...). Fails when no `CREATE TABLE` exists or the connection/backend cannot be resolved.

## Full example — Doris

```sql
-- @backend: doris
-- @connection: env:DSN_DORIS_RO
-- @description: New user detail table
-- @note: Always filter on active_date (partition column).
-- @note: Use COUNT(DISTINCT device_id) for user metrics.
-- @derived: ad_platform: split_part(attr_after, '~', 4)
-- @derived: total_user: COUNT(DISTINCT device_id)

CREATE TABLE `ugstra`.`dws_new_user_retention_nd` (
  `active_date` date NOT NULL COMMENT 'User active date, yyyy-MM-DD',
  `device_id` varchar(64) NOT NULL COMMENT 'Unique device_id identifier',
  `attr_after` varchar(16) COMMENT 'Media source after attribution'
) ENGINE=OLAP
DUPLICATE KEY(`active_date`, `device_id`)
COMMENT 'New user detail table'
DISTRIBUTED BY HASH(`device_id`) BUCKETS 32;
```

Resulting derived fields: `ad_platform`, `total_user`.

## Full example — SQLite

```sql
-- @backend: sqlite
-- @connection: sqlite:///demo.db
-- @description: Demo orders table
-- @field: status: paid / refunded / pending
-- @derived: total_amount: sum(amount) -- Total order amount
-- @derived: avg_ticket: avg(amount) -- Average order amount

CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL COMMENT 'Customer id',
  amount REAL COMMENT 'Order amount in USD',
  status TEXT COMMENT 'Order status',
  created_at TEXT COMMENT 'Order time, YYYY-MM-DD HH:MM:SS'
);
```

## Full example — ClickHouse

```sql
-- @backend: clickhouse
-- @connection: env:DSN_CLICKHOUSE_RO
-- @description: Event table
-- @note: Filter on event_date (partition key).
-- @derived: uniq_users: uniqExact(user_id) -- Distinct users
-- @derived: paid_amount: <<<
--   sumIf(amount, event_name = 'pay')
-- >>> Total paid amount

CREATE TABLE analytics.events (
  event_date Date COMMENT 'Event date',
  user_id UInt64 COMMENT 'User id',
  event_name LowCardinality(String) COMMENT 'Event name',
  amount Decimal(10,2) COMMENT 'Amount in USD'
) ENGINE = MergeTree()
PARTITION BY toYYYYMM(event_date)
ORDER BY (event_date, user_id)
COMMENT 'Event table';
```

ClickHouse DSN notes:

- `clickhouse://` talks to the **HTTP interface** (default port 8123); `clickhouses://` uses TLS (default 8443). This is not the native 9000 protocol.
- `?secure=1` upgrades a `clickhouse://` DSN to HTTPS; `?database=analytics` overrides the database from the path.
- Requires `clickhouse_connect` (`pip install clickhouse-connect`); values come back as native Python types (`Decimal`, `datetime`, `None` for NULL).

## Full example — HDFS

```sql
-- @backend: hdfs
-- @connection: env:DSN_HDFS_EVENTS
-- @description: Event log stored as parquet files on HDFS
-- @note: Filter on dt; the whole directory is scanned otherwise.
-- @note: SQL runs locally in DuckDB, so aggregate before returning rows.
-- @field: status: paid / refunded / pending
-- @derived: paid_amount: sum(if(status = 'paid', amount, 0)) -- Paid amount

CREATE TABLE events (
  id BIGINT COMMENT 'Event id',
  user_id VARCHAR(64) COMMENT 'User id',
  amount DOUBLE COMMENT 'Amount in USD',
  status VARCHAR(16) COMMENT 'Order status',
  dt DATE COMMENT 'Partition: event date, yyyy-MM-dd'
);
```

with `DSN_HDFS_EVENTS=hdfs://namenode:8020/user/ugstra/warehouse/events`.

HDFS DSN notes:

- The path may be a single file, a glob (`.../events/*.parquet`, `.../events/dt=2026-12-0[1-7]`, `.../part-{0,1}.parquet`) or a directory, which is scanned recursively. Glob characters match within one path segment; `key=value` directories below the first glob segment still become columns.
- Hive-style `key=value` directories (`dt=2026-12-01/`) become columns named after the key; `?partitioning=none` disables that.
- The format comes from the file extension (`.parquet`, `.orc`, `.csv`, `.tsv`, `.json`, `.arrow`) and defaults to `parquet`; override it with `?format=csv` when the extension is missing or wrong. `tsv` is CSV with a tab delimiter, so a directory of tab-separated files needs `?format=tsv`.
- CSV/TSV files are read as headerless by default (`?header=false`): every row is data. Add `?header=true` when the first row holds the column names. Headerless columns are named:
  1. after the DDL columns, **by position**, leaving out Hive partition keys (`dt`), which come from the directories;
  2. `f0, f1, ...` when there is no DDL (a `query --connection` without `--table`).

  So the DDL must list the file columns in the order they appear in the file. A column count that differs from the file fails the read (`register --verify` catches it); a wrong order with the right count is not detected and mislabels the data. With `?header=true` the header names are used and the DDL names are not. `?header=` applies to csv/tsv only; other formats ignore it. Column types are still inferred from the data, not taken from the DDL; `CAST` in the SQL when needed.
- The registered name is created as a DuckDB view, so `db.table`, `table` and the last path segment all work in the SQL.
- Needs `pyarrow` and `duckdb` (`pip install pyarrow duckdb`); the DSN additionally needs a JVM plus libhdfs: set `JAVA_HOME`, and `ARROW_LIBHDFS_DIR` when libhdfs is not on the loader path.
- pyarrow reads, DuckDB computes locally: the scan happens on this machine, so filter on partition columns and keep the result set small.
