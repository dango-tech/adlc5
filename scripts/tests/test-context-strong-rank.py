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

    def test_verifier_failure_without_a_commit_counts(self):
        with tempfile.TemporaryDirectory() as d:
            row = signals.make_signal("verifier_fail", "a.py", "strong", "telemetry", "2026-01-01T00:00:00Z", stage="verify")
            self.assertNotIn("commit", row)
            with mock.patch.object(signals, "load_store", return_value=[row, sig("fix", "a.py", "c1")]):
                self.assertTrue(signals.is_strong(row))
                self.assertEqual(signals.load_strong_paths(Path(d)), {"a.py": 2})

    def _ws(self, tmp):
        ws = Path(tmp)
        body = "def render_widget(x):\n    return x\n"
        for name in ("alpha", "beta"):  # identical text, so they tie and the name decides
            (ws / "src").mkdir(exist_ok=True)
            (ws / "src" / f"{name}.py").write_text(body, encoding="utf-8")
        signals.write_store(ws, [sig("fix", "src/beta.py", "c1"), sig("revert", "src/beta.py", "c2")])
        return ws

    def _order(self, ws, stage, flag, disable=()):
        env = {"ADLC5_STRONG_RANK": "1" if flag else "0"}
        with mock.patch.dict(os.environ, env):
            bundle = assemble.assemble(ws, stage, "render_widget", registry=None, disable=disable)
        return [i["path"] for i in bundle["items"] if i["path"].startswith("src/")]

    def test_boost_outranks_an_equal_file_on_plan_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = self._ws(tmp)
            self.assertEqual(self._order(ws, "plan", False)[:2], ["src/alpha.py", "src/beta.py"])  # tie: name order
            self.assertEqual(self._order(ws, "plan", True)[:2], ["src/beta.py", "src/alpha.py"])   # strong history wins
            self.assertEqual(self._order(ws, "verify", True)[:2], ["src/alpha.py", "src/beta.py"])  # verify is not boosted
            self.assertEqual(self._order(ws, "plan", True, disable=("lessons",))[:2], ["src/beta.py", "src/alpha.py"])  # lesson cards off, flag on


if __name__ == "__main__":
    unittest.main()
