# -*- coding: utf-8 -*-
from typing import List, Any
import os
from pathlib import Path
import tempfile
import json
from pydantic import BaseModel, Field
from .errors import ErrorCode, ZhaoyaoError
from .output import OutputFormat, json_dumps, markdown_escape
from .parser import ParsedDDL
from . import sqls
from . import _version

_SKILL_ROOT = Path(__file__).resolve().parents[2]
_CATEROY = _version.__category__
_REGISTRY_NAME = "tables.json"
_REGISTRY_SUBPATH = Path(_version.__title__) / _REGISTRY_NAME

def _env_dir(name: str) -> Path | None:
    path = os.environ.get(name, None)
    if path is None:
        return None
    path = Path(path).expanduser()
    return path if path.is_dir() else None

def registry_agent() -> Path | None:
    """registry path used by current agent"""
    agent_path = _env_dir("YACODE_AGENT_PATH")
    if agent_path is None:
        return None
    return agent_path / _CATEROY / _REGISTRY_SUBPATH

def registry_candidates(skill_root: str | Path | None = None) -> List[Path]:
    """Highest priority first:

    1. ${YACODE_AGENT_PATH}/_CATEROY/_REGISTRY_SUBPATH
    2. ${YACODE_AGENT_HOME}/.{_CATEROY}/_REGISTRY_SUBPATH
    3. <SKILL>/assets/_REGISTRY_NAME
    """
    cands: List[Path] = []
    agent_path = _env_dir("YACODE_AGENT_PATH")
    agent_home = _env_dir("YACODE_AGENT_HOME")
    if agent_path is not None:
        cands.append(agent_path / _CATEROY / _REGISTRY_SUBPATH)
    if agent_home is not None:
        cands.append(agent_home / f".{_CATEROY}" / _REGISTRY_SUBPATH)
    root = Path(skill_root) if skill_root is not None else _SKILL_ROOT
    cands.append(root / "assets" / _REGISTRY_NAME)
    return cands

class ParsedTables(BaseModel):
    version: int = Field(default=1)
    tables: dict[str, ParsedDDL] = Field(
        default_factory=dict, description="A dict of parsed tables"
    )

    def _get_items(self) -> List[dict[str, Any]]:
        items: List[dict[str, Any]] = [
            {
                "key": parsed.key, "name": parsed.name,
                "backend": parsed.backend, "description": parsed.description,
                "columns": len(parsed.columns), "derived": len(parsed.derived),
                "path": parsed.path
            }
            for parsed in sorted(self.tables.values(), key=lambda p: p.key)
        ]
        return items

    def to_dict(self) -> dict[str, List[dict[str, Any]]]:
        items: List[dict[str, Any]] = self._get_items()
        return {"count": len(items), "tables": items}

    def describe(self, otype: OutputFormat) -> str:
        items: List[dict[str, Any]] = self._get_items()
        if otype == OutputFormat.JSON:
            return json_dumps(items)
        elif otype == OutputFormat.MARKDOWN:
            if not items:
                return "No tables registered."
            else:
                lines: List[str] = []
                lines.extend([
                    "| table | backend | columns | derived | description |",
                    "| --- | --- | --- | --- | --- |"
                ])
                for item in items:
                    desc = markdown_escape(str(item["description"]))
                    lines.append(
                        f"| {item['name']} | {item['backend']} "
                        f"| {item['columns']} | {item['derived']} | {desc} |"
                    )
                return "\n".join(lines)

class ParsedRegistry:
    """Layered registry.

    Reading merges every layer, higher priority layers override lower ones.
    Writing (register / unregister / save) only touches one layer, `path_`:
        - `path` if given explicitly (single layer, no merging)
        - `registry_agent()` if `all_agents` is False
        - otherwise highest priority candidate path besides `registry_agent()`
    """
    def __init__(
        self, path: str | Path | None = None, all_agents: bool = False,
        skill_root: str | Path | None = None
    ) -> None:
        if path is not None:
            self.candidates_ = [Path(path)]
            self.path_ = self.candidates_[0]
        else:
            self.candidates_ = registry_candidates(skill_root)
            current = registry_agent()
            if not all_agents:
                self.path_ = current or self.candidates_[0]
            else:
                indx = 1 if current else 0
                self.path_ = self.candidates_[indx]
        self._layer: ParsedTables | None = None
        self._merged: ParsedTables | None = None
        self.load()

    def to_dict(self) -> dict[str, List[dict[str, Any]]]:
        output: dict[str, Any] = {
            "registry": str(self.path_),
            "registries": [str(path) for path in self.candidates_]
        }
        output.update(self._merged.to_dict())
        return output

    def describe(self, otype: OutputFormat) -> str:
        return self._merged.describe(otype=otype)

    def load(self) -> ParsedTables:
        """Load all layers, returns the merged view"""
        if self._layer is None:
            self._layer = self._load_tables(self.path_)
        if self._merged is None:
            merged = ParsedTables()
            for path in reversed(self.candidates_):
                if path == self.path_:
                    tables = self._layer
                else:
                    tables = self._load_tables(path)
                merged.tables.update(tables.tables)
            self._merged = merged
        return self._merged

    def _load_tables(self, path: Path) -> ParsedTables:
        if not path.is_file():
            return ParsedTables()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ZhaoyaoError(
                errmsg=f"Registry invalid JSON: {path}: {exc}",
                errcode=ErrorCode.DDL_ERROR,
                hint="Fix or delete the registry file and the register"
            )
        return ParsedTables.model_validate(data)

    @property
    def tables(self) -> dict[str, ParsedDDL]:
        return self.load().tables

    def _refresh(self) -> None:
        self._merged = None
        self.load()

    def save(self) -> bool:
        self.path_.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(
            dir=self.path_.parent, prefix="tables-", suffix=".json"
        )
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        tmp_path.write_text(
            self._layer.model_dump_json(indent=2), encoding="utf-8"
        )
        tmp_path.replace(self.path_)
        return True

    def _get_from(
        self, tables: dict[str, ParsedDDL], key: str
    ) -> ParsedDDL | None:
        if not key:
            return None
        key = sqls.normalize(key)
        if key in tables:
            return tables[key]
        table = key.split(".")[-1]
        matches = [
            parsed for rkey, parsed in tables.items()
            if rkey.split(".")[-1] == table
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    def get(self, key: str) -> ParsedDDL | None:
        return self._get_from(self.tables, key)

    def require(self, key: str) -> ParsedDDL:
        parsed = self.get(key)
        if parsed is None:
            raise ZhaoyaoError(
                errmsg=f"Table {key} not registered",
                errcode=ErrorCode.NOT_EXISTS
            )
        return parsed

    def register(self, parsed: ParsedDDL, force: bool = False) -> bool:
        """Register into the write layer `path_` only"""
        if (parsed.key in self.tables) and (not force):
            raise ZhaoyaoError(
                errmsg=f"Table '{parsed.key}' already registered",
                errcode=ErrorCode.KEY_EXISTS,
                hint="Pass --force to overwrite the existing registration"
            )
        self._layer.tables[parsed.key] = parsed
        self._refresh()
        return True

    def unregister(self, key: str) -> bool:
        """Remove a table from the write layer `path_` only"""
        registered = self._get_from(self._layer.tables, key)
        if registered is not None:
            self._layer.tables.pop(registered.key, None)
            self._refresh()
            return True
        if self.get(key) is not None:
            others = [
                str(path) for path in self.candidates_
                if ((path != self.path_) and
                    (self._get_from(self._load_tables(path).tables, key)))
            ]
            raise ZhaoyaoError(
                errmsg=f"Table {key} not registered in {self.path_}",
                errcode=ErrorCode.NOT_EXISTS,
                hint=(
                    f"It is registered in {', '.join(others)}; "
                    "pass --registry <path> to remove it there"
                )
            )
        return False
