# -*- coding: utf-8 -*-
import unittest
import tempfile
from pathlib import Path
from unittest import mock

from .utils import add_import_path, pyarrow_fs
_ROOT = add_import_path()

from zhaoyaojian import base, hdfs, ZhaoyaoError

class TestHDFSBackend(unittest.TestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.tmp_path_ = Path(temp_dir)

    def test_hdfs_dsn(self):
        backend = hdfs.HDFSBackend("hdfs://namenode:8020/user/ugstra/dws")
        self.assertEqual(backend.host_, "namenode")
        self.assertEqual(backend.port_, 8020)
        self.assertEqual(backend.path_, "/user/ugstra/dws")
        self.assertEqual(backend.format_, "parquet")
        self.assertEqual(backend.partitioning_, "hive")
        ## the last segment names the relation, `db.table` is a schema + view
        self.assertEqual(backend._view_pairs("ugstra.dws"), [
            ("", "dws"), ("ugstra", "dws")
        ])

        user = hdfs.HDFSBackend("hdfs://bob@namenode/dws/dt=2026-12-01")
        self.assertEqual(user.user_, "bob")
        self.assertEqual(user.port_, 0)
        ## a partition dir is not a name, and a glob is skipped as well
        self.assertEqual(user._relation_alias(), "dws")
        glob = hdfs.HDFSBackend("hdfs://h:8020/a/b/*.parquet?format=csv")
        self.assertEqual(glob._relation_alias(), "b")
        self.assertEqual(glob.format_, "csv")

        ## no host: the client's `fs.defaultFS` is used
        default = hdfs.HDFSBackend("hdfs:///user/ugstra/dws")
        self.assertEqual(default.host_, "")
        self.assertEqual(base.infer_backend("hdfs://h:8020/p"), "hdfs")

        for bad in ["doris://h:9030/db", "hdfs://namenode:8020"]:
            with self.assertRaises(ZhaoyaoError):
                hdfs.HDFSBackend(bad)
        with self.assertRaises(ZhaoyaoError):
            hdfs.HDFSBackend("hdfs://h:8020/p?format=avro")

    def test_hdfs_views_dedup(self):
        backend = hdfs.HDFSBackend("hdfs://h:8020/user/ugstra/dws")
        ## the path alias and the bare registered name are the same view
        self.assertEqual(backend._view_pairs("dws"), [("", "dws")])
        self.assertEqual(backend._view_pairs(""), [("", "dws")])
        ## catalog.db.table keeps the last two parts
        self.assertEqual(
            backend._view_pairs("cata.ugstra.dws"),
            [("", "dws"), ("ugstra", "dws")]
        )

    def _write_parquet(self, path: Path) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq
        pq.write_table(
            pa.table({
                "id": [1, 2, 3], "amount": [10.5, 20.0, 5.5],
                "status": ["paid", "paid", "refunded"]
            }),
            path
        )

    def test_hdfs_query(self):
        """The whole read + SQL path, with the HDFS filesystem swapped for a
        local one; skipped when pyarrow / duckdb are not installed"""
        pafs = pyarrow_fs(self)
        data_dir = self.tmp_path_ / "warehouse" / "dws"
        data_dir.mkdir(parents=True)
        self._write_parquet(data_dir / "part-0.parquet")

        backend = hdfs.HDFSBackend(f"hdfs://namenode:8020{data_dir}")
        with mock.patch.object(
            pafs, "HadoopFileSystem",
            side_effect=lambda **kwargs: pafs.LocalFileSystem()
        ):
            result = backend.query(
                "SELECT status, sum(amount) AS total FROM dws "
                "GROUP BY status ORDER BY status",
                table="ugstra.dws"
            )
        self.assertEqual(result.backend, "hdfs")
        self.assertEqual(result.columns, ["status", "total"])
        self.assertEqual(result.rows, [("paid", 30.5), ("refunded", 5.5)])

        ## the registered `db.table` name resolves as well
        with mock.patch.object(
            pafs, "HadoopFileSystem",
            side_effect=lambda **kwargs: pafs.LocalFileSystem()
        ):
            qualified = backend.query(
                "SELECT count(*) FROM ugstra.dws", table="ugstra.dws"
            )
        self.assertEqual(qualified.rows[0], (3,))

    def test_hdfs_default_host(self):
        """No host in the DSN: libhdfs gets `host="default"`, no port"""
        fake = mock.MagicMock()
        hdfs.HDFSBackend("hdfs:///user/ugstra/dws")._filesystem(fake)
        fake.HadoopFileSystem.assert_called_once_with(host="default")
        fake.reset_mock()
        hdfs.HDFSBackend("hdfs://bob@nn:9000/dws")._filesystem(fake)
        fake.HadoopFileSystem.assert_called_once_with(
            host="nn", port=9000, user="bob"
        )

    def test_hdfs_glob(self):
        pafs = pyarrow_fs(self)
        root = self.tmp_path_ / "events"
        for day in ["2026-12-01", "2026-12-02", "2026-12-03"]:
            (root / f"dt={day}").mkdir(parents=True)
            self._write_parquet(root / f"dt={day}" / "part-0.parquet")
        (root / "dt=2026-12-01" / "_SUCCESS").write_text("")

        def run(path: str, sqlstr: str):
            backend = hdfs.HDFSBackend(f"hdfs://h:8020{root}/{path}")
            with mock.patch.object(
                pafs, "HadoopFileSystem",
                side_effect=lambda **kwargs: pafs.LocalFileSystem()
            ):
                return backend.query(sqlstr)

        ## a glob over partition dirs keeps `dt` as a column
        result = run(
            "dt=2026-12-0[12]/*.parquet",
            "SELECT dt, count(*) FROM events GROUP BY dt ORDER BY dt"
        )
        self.assertEqual(
            [tuple(map(str, row)) for row in result.rows],
            [("2026-12-01", "3"), ("2026-12-02", "3")]
        )
        ## brace alternatives, and a glob matching directories
        braces = run("dt=2026-12-{01,03}", "SELECT count(*) FROM events")
        self.assertEqual(braces.rows[0], (6,))
        with self.assertRaises(ZhaoyaoError):
            run("dt=2027-*/*.parquet", "SELECT 1")

    def test_hdfs_tsv(self):
        pafs = pyarrow_fs(self)
        path = self.tmp_path_ / "orders.tsv"
        path.write_text("id\tstatus\n1\tpaid\n2\trefunded\n")
        backend = hdfs.HDFSBackend(f"hdfs://h:8020{path}?header=true")
        self.assertEqual(backend.format_, "tsv")
        with mock.patch.object(
            pafs, "HadoopFileSystem",
            side_effect=lambda **kwargs: pafs.LocalFileSystem()
        ):
            result = backend.query(
                "SELECT id, status FROM \"orders.tsv\" ORDER BY id"
            )
        self.assertEqual(result.columns, ["id", "status"])
        self.assertEqual(result.rows, [(1, "paid"), (2, "refunded")])

    def test_hdfs_csv_options(self):
        """`?header=` parsing; csv/tsv only, other formats ignore it"""
        ## no header row by default
        default = hdfs.HDFSBackend("hdfs://h:8020/a/orders.tsv")
        self.assertFalse(default.header_)
        backend = hdfs.HDFSBackend(
            "hdfs://h:8020/a/orders?format=csv&header=TRUE"
        )
        self.assertTrue(backend.header_)
        for ignored in [
            "hdfs://h:8020/a/orders.parquet?header=true",
            "hdfs://h:8020/a/orders.orc?header=maybe",
        ]:
            self.assertFalse(hdfs.HDFSBackend(ignored).header_, msg=ignored)
        for bad in [
            "hdfs://h:8020/a/orders.csv?header=maybe",
            "hdfs://h:8020/a/orders.csv?header=0",
        ]:
            with self.assertRaises(ZhaoyaoError, msg=bad):
                hdfs.HDFSBackend(bad)

    def test_hdfs_headerless(self):
        """Headerless tsv files: the DDL names by position with the
        partition key left out, or `f0, f1, ...` without a DDL"""
        pafs = pyarrow_fs(self)
        root = self.tmp_path_ / "events"
        for day, rows in [
            ("2026-12-01", "1\tpaid\t10\n2\trefunded\t5\n"),
            ("2026-12-02", "3\tpaid\t7\n"),
        ]:
            (root / f"dt={day}").mkdir(parents=True)
            (root / f"dt={day}" / "part-0.tsv").write_text(rows)
        ddl = ["id", "status", "dt", "amount"]

        def run(path: str, sqlstr: str, columns=None):
            backend = hdfs.HDFSBackend(f"hdfs://h:8020{root}{path}")
            with mock.patch.object(
                pafs, "HadoopFileSystem",
                side_effect=lambda **kwargs: pafs.LocalFileSystem()
            ):
                return backend.query(sqlstr, table="ugstra.events",
                                     columns=columns)

        ## no names anywhere: every row is data, columns are `f0, f1, ...`;
        ## headerless is the default, so `?header=` can be left out
        auto = run("?format=tsv", "SELECT * FROM events")
        self.assertEqual(auto.columns, ["f0", "f1", "f2", "dt"])
        self.assertEqual(len(auto.rows), 3)

        ## DDL names by position; `dt` is a partition key, not a file column
        sqlstr = (
            "SELECT dt, sum(amount) AS total, count(*) AS n FROM events "
            "WHERE status = 'paid' GROUP BY dt ORDER BY dt"
        )
        named = run("?format=tsv", sqlstr, columns=ddl)
        self.assertEqual(
            [tuple(map(str, row)) for row in named.rows],
            [("2026-12-01", "10", "1"), ("2026-12-02", "7", "1")]
        )
        ## a glob takes the DDL names as well
        globbed = run(
            "/dt=2026-12-0*?format=tsv&header=false",
            "SELECT count(*) FROM events WHERE status = 'paid'", columns=ddl
        )
        self.assertEqual(globbed.rows[0], (2,))

        ## names in the DSN are not used: the DDL names still apply
        dsn = run(
            "?format=tsv&header=false&columns=uid,state,pv",
            "SELECT * FROM events ORDER BY id", columns=ddl
        )
        self.assertEqual(dsn.columns, ["id", "status", "amount", "dt"])
        self.assertEqual(dsn.rows[0][:3], (1, "paid", 10))

        ## the DDL names are ignored when the files have a header row
        header = run(
            "?format=tsv&header=true", "SELECT * FROM events", columns=ddl
        )
        self.assertEqual(header.columns[:3], ["1", "paid", "10"])

        ## a column count other than the file's fails with a hint
        with self.assertRaises(ZhaoyaoError) as ctx:
            run(
                "?format=tsv&header=false", "SELECT 1",
                columns=["id", "status", "dt"]
            )
        self.assertIn("exactly 2 columns", ctx.exception.hint_)

    def test_hdfs_no_local_access(self):
        """The SQL cannot write or read local files through DuckDB"""
        pafs = pyarrow_fs(self)
        data_dir = self.tmp_path_ / "dws"
        data_dir.mkdir(parents=True)
        self._write_parquet(data_dir / "part-0.parquet")
        backend = hdfs.HDFSBackend(f"hdfs://h:8020{data_dir}")
        leak = self.tmp_path_ / "leak.csv"
        for sqlstr in [
            f"COPY (SELECT * FROM dws) TO '{leak}'",
            f"SELECT * FROM read_parquet('{data_dir}/part-0.parquet')",
        ]:
            with mock.patch.object(
                pafs, "HadoopFileSystem",
                side_effect=lambda **kwargs: pafs.LocalFileSystem()
            ):
                with self.assertRaises(ZhaoyaoError):
                    backend.query(sqlstr)
        self.assertFalse(leak.exists())

    def test_hdfs_truncation(self):
        pafs = pyarrow_fs(self)
        data_dir = self.tmp_path_ / "many"
        data_dir.mkdir(parents=True)
        self._write_parquet(data_dir / "part-0.parquet")
        backend = hdfs.HDFSBackend(f"hdfs://h:8020{data_dir}")
        with mock.patch.object(
            pafs, "HadoopFileSystem",
            side_effect=lambda **kwargs: pafs.LocalFileSystem()
        ):
            result = backend.query("SELECT * FROM many", max_rows=2)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.rows), 2)
        self.assertTrue(any("truncated" in w for w in result.warnings))
