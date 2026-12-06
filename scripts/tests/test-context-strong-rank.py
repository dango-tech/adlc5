#!/usr/bin/env python3
"""Strong-signal ranking: files with fix/revert history rank higher on plan only, and it is off by default."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import assemble, signals  # noqa: E402


def sig(kind, path, commit, tier="strong"):
    return signals.make_signal(kind, path, tier, "git", "2026-01-01T00:00:00Z", commit=commit)


class StrongRankTests(unittest.TestCase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ADLC5_STRONG_RANK", None)
            self.assertFalse(assemble.strong_rank_enabled())
        with mock.patch.dict(os.environ, {"ADLC5_STRONG_RANK": "1"}):
            self.assertTrue(assemble.strong_rank_enabled())

    def test_strong_paths_count_distinct_commits(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d)
            rows = [sig("fix", "a.py", "c1"), sig("revert", "a.py", "c2"), sig("fix", "b.py", "c1"), sig("cochange", "a.py", "c3", "weak")]
            with mock.patch.object(signals, "load_store", return_value=rows):
                self.assertEqual(signals.load_strong_paths(ws), {"a.py": 2, "b.py": 1})
                self.assertEqual(signals.load_strong_links(ws), {"a.py": [("b.py", 1)], "b.py": [("a.py", 1)]})


if __name__ == "__main__":
    unittest.main()
