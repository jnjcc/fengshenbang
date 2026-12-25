-- @backend: doris
-- @connection: env:ZHAOYAOJIAN_DSN_DORIS_RO
-- @database: ugstra
-- @note: count(distinct device_id), not rows, for user metrics
-- @note: reg_date is the acquisition cohort key
-- @note: always filter on reg_date or active_date
-- @note: datediff is between 0 and 29 (inclusive)
-- @note: login refers to the value on reg_date
-- @derived: ad_platform: split_part(attr_after, '~', 4)
-- @derived: LTVn: <<<
--     sum(if(datediff <= n, advert_rev + member_rev, 0)) /
--         count(distinct device_id)
-- >>> -- LTV(n) for a certain `reg_date` cohort
-- @derived: revenue: advert_rev + member_rev -- IAA plus membership revenue
-- @derived: users: count(distinct device_id) -- Cohort size
-- @derived: LTV_{n}_{m}: <<<
--     sum(if(datediff between {m} and {n}, revenue, 0)) / users
-- >>> -- Revenue per user from day {m} to day {n} of a `reg_date` cohort
-- @derived: LTV_growth_{n}: LTV_{n}_0 / LTV_0_0 -- LTV{n} as a multiple of day-0 LTV
-- @derived: ARPUn: <<<
--     sum(if(datediff <= n, advert_rev + member_rev, 0)) /
--         count(if(datediff <= n, active_date, NULL))
-- >>> -- ARPU(n) for a certain `reg_date` cohort
CREATE TABLE dws_new_user_retention_nd (
    device_id   STRING  COMMENT 'Unique device identifier (e.g., OAID, IDFA)',
    active_date DATE    COMMENT 'User active date',
    reg_date    DATE    COMMENT 'User acquisition date',
    datediff    INT     COMMENT 'Days since acquisition (active_date - reg_date)',
    attr_before STRING  COMMENT 'Media source before attribution',
    attr_after  STRING  COMMENT 'Media source after attribution',
    app_id      STRING  COMMENT 'Application identifier',
    app_version STRING  COMMENT 'Application version number',
    brand       STRING  COMMENT 'Device manufacturer / brand',
    model       STRING  COMMENT 'Device model name',
    user_age    TINYINT COMMENT 'User age',
    login       BOOLEAN COMMENT 'If login on reg_date',
    duration    BIGINT  COMMENT 'Total duration on active_date in seconds',
    install_ts  BIGINT  COMMENT 'Install time in Unix timestamp',
    exp_id      STRING  COMMENT 'Experiment id the current device_id belongs to',
    advert_rev  DECIMAL(18, 6) COMMENT 'In-app advertising (IAA) revenue on active_date',
    member_rev  DECIMAL(18, 6) COMMENT 'Membership revenue on active_date',

    CONSTRAINT chk_retention_days CHECK (datediff >= 0 AND datediff < 30)
)
COMMENT 'New user multi-day retention and monetization detail table';
