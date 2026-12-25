-- @backend: hdfs
-- @connection: hdfs://user@namenode:8020/user/ugstra/feature/event_day=202601*/?format=parquet
-- @database: ugstra
-- @description: Parsed feature log (of 2026-01) for the CTCVR model
-- @note: The DSN path is a directory; `event_day=.../` partition dirs become columns.
-- @note: SQL runs locally in DuckDB over the files pyarrow reads from HDFS,
-- @note: so keep the result small (aggregate, filter, LIMIT).
-- @note: Filter on event_day to avoid scanning the whole directory.
CREATE TABLE dws_ctcvr_feature (
    event_day STRING,
    reqid     STRING,
    is_click  TINYINT,
    is_conv   TINYINT,
    brand     STRING,
    model     STRING
);
