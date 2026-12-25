# -*- coding: utf-8 -*-
import unittest

from .utils import add_import_path
_ROOT = add_import_path()

from zhaoyaojian import DDLParser, ParsedDDL
from zhaoyaojian.derived import DerivedResolver

class TestDDLParser(unittest.TestCase):
    def setUp(self):
        self.parser_ = DDLParser()

    def test_example(self):
        sqlpath = _ROOT / "examples" / "dws_new_user_retention_nd.sql"
        sqlstr = sqlpath.read_text(encoding="utf-8")
        parsed: ParsedDDL = self.parser_.parse(sqlstr)
        self.assertEqual(parsed.name, "ugstra.dws_new_user_retention_nd")
        self.assertEqual(parsed.backend, "doris")
        self.assertEqual(parsed.connection, "env:ZHAOYAOJIAN_DSN_DORIS_RO")
        self.assertEqual(
            parsed.description,
            "New user multi-day retention and monetization detail table"
        )
        self.assertEqual(len(parsed.columns), 17)
        self.assertEqual(len(parsed.options), 1)
        self.assertEqual(len(parsed.notes), 5)
        self.assertEqual(
            [(df.name, df.params) for df in parsed.derived], [
                ("ad_platform", []), ("LTVn", []), ("revenue", []), ("users", []),
                ("LTV_{n}_{m}", ["n", "m"]), ("LTV_growth_{n}", ["n"]),
                ("ARPUn", [])
            ]
        )
        self.assertEqual(
            parsed.derived[0].expression, "split_part(attr_after, '~', 4)"
        )
        self.assertEqual(parsed.derived[1].name, "LTVn")
        self.assertEqual(
            parsed.derived[4].expression,
            "sum(if(datediff between {m} and {n}, revenue, 0)) / users"
        )
        self.assertEqual(parsed.derived[6].name, "ARPUn")
        self.assertEqual(len(parsed.warnings), 0)

        resolver = DerivedResolver(
            parsed.derived, [col.name for col in parsed.columns]
        )
        ltv = resolver.resolve("LTV_7_0")
        self.assertEqual(
            ltv.expression,
            "sum(if(datediff between 0 and 7, (advert_rev + member_rev), 0)) "
            "/ count(distinct device_id)"
        )
        self.assertEqual(
            ltv.meaning,
            "Revenue per user from day 0 to day 7 of a `reg_date` cohort"
        )
        growth = resolver.resolve("LTV_growth_30")
        self.assertEqual(
            growth.expression,
            "(sum(if(datediff between 0 and 30, (advert_rev + member_rev), 0))"
            " / count(distinct device_id)) / "
            "(sum(if(datediff between 0 and 0, (advert_rev + member_rev), 0))"
            " / count(distinct device_id))"
        )

    def _parse_derived(self, directives: str, columns: str = "x INT"):
        sqlstr = (
            "-- @backend: sqlite\n-- @connection: sqlite:////tmp/x.db\n"
            f"{directives}\nCREATE TABLE t ({columns});"
        )
        parsed = self.parser_.parse(sqlstr)
        resolver = DerivedResolver(
            parsed.derived, [col.name for col in parsed.columns]
        )
        return parsed, resolver

    def test_derived_chain(self):
        parsed, resolver = self._parse_derived(
            "-- @derived: total: sum(x)\n"
            "-- @derived: cnt: count(x)\n"
            "-- @derived: avg_x: total / cnt -- average\n"
            "-- @derived: avg_pct: avg_x * 100\n"
            "-- @derived: label: concat('total', \"cnt\", total_x)\n"
            "-- @derived: shadow: x + 1\n"
            "-- @derived: x: sum(x)\n"
            "-- @derived: call: total(x)",
        )
        self.assertEqual(parsed.derived[2].expanded, "sum(x) / count(x)")
        self.assertEqual(parsed.derived[3].expanded, "(sum(x) / count(x)) * 100")
        ## quoted text, unknown names, columns and function names are untouched
        self.assertEqual(parsed.derived[4].expanded, "")
        self.assertEqual(resolver.resolve("shadow").expression, "x + 1")
        self.assertEqual(resolver.resolve("call").expression, "total(x)")
        self.assertEqual(len(parsed.warnings), 1)
        self.assertIn("has the name of a column", parsed.warnings[0])

    def test_quoted(self):
        sqlstr = """
        -- @backend: sqlite
        -- @connection: /tmp/x.db
        CREATE TABLE t (
          `a` varchar(10) COMMENT 'first, second it''s fine',
          `b` decimal(10, 2) NOT NULL COMMENT 'b'
        );
        """
        parsed = self.parser_.parse(sqlstr.strip())
        self.assertEqual(parsed.columns[0].meaning, "first, second it's fine")
        self.assertEqual(parsed.columns[1].type, "decimal(10, 2)")
        self.assertFalse(parsed.columns[1].nullable)

    def test_inline_comments(self):
        sqlstr = """
        -- @backend: sqlite
        -- @connection: sqlite:////tmp/x.db
        -- plain full-line comment, with a comma
        CREATE TABLE t ( /* block, with comma */
          id INT, -- user's id
          a VARCHAR(10) COMMENT 'keep -- this, and /* this */', -- a, b
          /* multi-line
             comment, with comma */
          b DECIMAL(10, 2) /* inline */ NOT NULL
        ) COMMENT 'table -- comment'; -- trailing
        """
        parsed = self.parser_.parse(sqlstr.strip())
        self.assertEqual([col.name for col in parsed.columns], ["id", "a", "b"])
        self.assertEqual(parsed.columns[0].type, "INT")
        self.assertEqual(parsed.columns[1].meaning, "keep -- this, and /* this */")
        self.assertEqual(parsed.columns[2].type, "DECIMAL(10, 2)")
        self.assertFalse(parsed.columns[2].nullable)
        self.assertEqual(parsed.description, "table -- comment")
        self.assertEqual(parsed.warnings, [])

    def test_tail_clauses(self):
        sqlstr = """
        -- @backend: doris
        -- @connection: env:DSN_DORIS_RO
        CREATE TABLE `db`.`t` (
          `id` BIGINT NOT NULL COMMENT 'id',
          `dt` DATE COMMENT 'partition date',
          INDEX idx_dt (`dt`) USING INVERTED
        ) ENGINE=OLAP
        DUPLICATE KEY(`id`, `dt`)
        COMMENT 'doris table comment'
        PARTITION BY RANGE(`dt`) (PARTITION p1 VALUES LESS THAN ('2026-01-01'))
        DISTRIBUTED BY HASH(`id`) BUCKETS 32
        PROPERTIES ("replication_num" = "1", "comment" = "not the table comment");
        CREATE TABLE other (x INT) COMMENT 'ignored';
        """
        parsed = self.parser_.parse(sqlstr.strip())
        self.assertEqual([col.name for col in parsed.columns], ["id", "dt"])
        self.assertEqual(parsed.description, "doris table comment")
        self.assertEqual(parsed.options, [
            "INDEX idx_dt (`dt`) USING INVERTED",
            "ENGINE=OLAP",
            "DUPLICATE KEY(`id`, `dt`)",
            "PARTITION BY RANGE(`dt`) (PARTITION p1 VALUES LESS THAN ('2026-01-01'))",
            "DISTRIBUTED BY HASH(`id`) BUCKETS 32",
            'PROPERTIES ("replication_num" = "1", "comment" = "not the table comment")',
        ])

    def test_keyword_columns(self):
        sqlstr = """
        -- @backend: sqlite
        -- @connection: sqlite:////tmp/x.db
        CREATE TABLE t (
          key TEXT COMMENT 'kv key',
          index INT,
          partition VARCHAR(10),
          name CHARACTER VARYING(20) COMMENT 'pg style',
          code CHARACTER(4) CHARACTER SET utf8 NOT NULL,
          bare,
          PRIMARY KEY (key),
          KEY idx_name (name),
          KEY `idx_code`(code),
          UNIQUE (code),
          CONSTRAINT chk CHECK (index >= 0)
        ) WITHOUT ROWID;
        """
        parsed = self.parser_.parse(sqlstr.strip())
        self.assertEqual(
            [(col.name, col.type) for col in parsed.columns], [
                ("key", "TEXT"), ("index", "INT"), ("partition", "VARCHAR(10)"),
                ("name", "CHARACTER VARYING(20)"), ("code", "CHARACTER(4)"),
                ("bare", ""),
            ]
        )
        self.assertFalse(parsed.columns[4].nullable)
        self.assertEqual(parsed.options, [
            "PRIMARY KEY (key)", "KEY idx_name (name)", "KEY `idx_code`(code)",
            "UNIQUE (code)", "CONSTRAINT chk CHECK (index >= 0)", "WITHOUT ROWID",
        ])
        self.assertEqual(parsed.warnings, [])
