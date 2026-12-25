# -*- coding: utf-8 -*-
import unittest
from unittest import mock
import tempfile
import json
from pathlib import Path

from .utils import add_import_path
_ROOT = add_import_path()
from zhaoyaojian import ParsedRegistry, ZhaoyaoError, make_parser, __title__

_DDL = """\
-- @backend: sqlite
-- @connection: sqlite:////tmp/x.db
-- @description: {desc}
CREATE TABLE {name} (id INTEGER);
"""

def _parse(name: str, desc: str = "d"):
    return make_parser().parse(_DDL.format(name=name, desc=desc))

def _write(path: Path, *tables) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "tables": {t.key: t.model_dump() for t in tables}}
    path.write_text(json.dumps(data), encoding="utf-8")

def _keys(path: Path) -> set:
    return set(json.loads(path.read_text(encoding="utf-8"))["tables"])

class TestLayeredRegistry(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.agent_home_ = tmp / "agent_home"
        self.agent_path_ = tmp / "agent_home" / ".moliqing"
        self.skill_ = tmp / "skill"
        for path in (self.agent_home_, self.agent_path_, self.skill_):
            path.mkdir()
        tables = "tables.json"
        self.p_agent_ = self.agent_path_ / f"fabao/{__title__}/{tables}"
        self.p_shared_ = self.agent_home_ / f".fabao/{__title__}/{tables}"
        self.p_skill_ = self.skill_ / "assets" / "tables.json"

    def set_env(self, agent_home: bool = True, agent_path: bool = True):
        env = {}
        if agent_home:
            env["YACODE_AGENT_HOME"] = str(self.agent_home_)
        if agent_path:
            env["YACODE_AGENT_PATH"] = str(self.agent_path_)
        patcher = mock.patch.dict("os.environ", env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def registry(self, **kwargs) -> ParsedRegistry:
        return ParsedRegistry(skill_root=self.skill_, **kwargs)

    def test_paths_priority(self):
        self.set_env()
        self.assertEqual(
            self.registry().candidates_,
            [self.p_agent_, self.p_shared_, self.p_skill_]
        )

    def test_paths_without_agent_home(self):
        self.set_env(agent_home=False)
        self.assertEqual(
            self.registry().candidates_,
            [self.p_agent_, self.p_skill_]
        )

    def test_merge_override(self):
        self.set_env()
        _write(self.p_skill_, _parse("a", "skill"), _parse("s", "skill"))
        _write(self.p_shared_, _parse("a", "shared"))
        _write(self.p_agent_, _parse("b", "agent"))
        reg = self.registry()
        self.assertEqual(set(reg.tables), {"a", "b", "s"})
        self.assertEqual(reg.require("a").description, "shared")
        self.assertEqual(len(reg.to_dict()["registries"]), 3)

    def test_save_highest_priority(self):
        self.set_env()
        _write(self.p_skill_, _parse("h"))
        reg = self.registry()
        self.assertEqual(reg.path_, self.p_agent_)
        reg.register(_parse("n"))
        reg.save()
        ## only the new table lands in the write layer, lower layers untouched
        self.assertEqual(_keys(self.p_agent_), {"n"})
        self.assertEqual(_keys(self.p_skill_), {"h"})
        self.assertEqual(set(self.registry().tables), {"h", "n"})

    def test_save_without_agent(self):
        self.set_env(agent_home=False)
        reg = self.registry(all_agents=True)
        self.assertEqual(reg.path_, self.p_skill_)
        reg.register(_parse("n"))
        reg.save()
        self.assertEqual(_keys(self.p_skill_), {"n"})
        self.assertFalse(self.p_agent_.exists())

    def test_save_all_agents(self):
        self.set_env()
        reg = self.registry(all_agents=True)
        self.assertEqual(reg.path_, self.p_shared_)
        reg.register(_parse("n"))
        reg.save()
        self.assertEqual(_keys(self.p_shared_), {"n"})
        self.assertFalse(self.p_agent_.exists())

    def test_register_shadow_needs_force(self):
        self.set_env()
        _write(self.p_skill_, _parse("a", "skill"))
        reg = self.registry()
        with self.assertRaises(ZhaoyaoError):
            reg.register(_parse("a", "agent"))
        reg.register(_parse("a", "agent"), force=True)
        self.assertEqual(reg.require("a").description, "agent")

    def test_unregister_other_layer(self):
        self.set_env()
        _write(self.p_skill_, _parse("h"))
        reg = self.registry()
        with self.assertRaises(ZhaoyaoError) as ctx:
            reg.unregister("h")
        self.assertIn(str(self.p_skill_), ctx.exception.to_dict()["hint"])
        self.assertFalse(reg.unregister("nosuch"))

    def test_unregister_reveals_lower(self):
        self.set_env()
        _write(self.p_skill_, _parse("a", "skill"))
        _write(self.p_agent_, _parse("a", "agent"))
        reg = self.registry()
        self.assertTrue(reg.unregister("a"))
        self.assertEqual(reg.require("a").description, "skill")

    def test_explicit_path(self):
        self.set_env()
        _write(self.p_skill_, _parse("h"))
        path = self.skill_ / "custom.json"
        reg = self.registry(path=path)
        self.assertEqual(reg.candidates_, [path])
        self.assertEqual(reg.tables, {})
