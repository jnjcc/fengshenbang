# -*- coding: utf-8 -*-
import unittest
from pathlib import Path
import sys

def add_import_path(scripts: str = "scripts") -> Path:
    """Add `scripts` to import path, and return root path"""
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / scripts))
    return root

def pyarrow_fs(test: unittest.TestCase) -> object:
    """`pyarrow.fs`, skipping `test` when pyarrow / duckdb are missing"""
    try:
        import duckdb ## noqa: F401
        import pyarrow.dataset ## noqa: F401
        import pyarrow.fs as pafs
    except ImportError:
        test.skipTest("pyarrow and duckdb needed for the HDFS backend")
    return pafs
