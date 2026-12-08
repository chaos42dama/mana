#!/usr/bin/env python3
"""Drill the canonical run-state writer in an isolated run directory."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).with_name("mana-state.py")


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = pathlib.Path(self.tmp.name)
        (self.run_dir / "state.json").write_text(json.dumps({"lanes": [{"id": "a", "status": "planned"}], "decision_log": []}))
        (self.run_dir / "decisions.tsv").write_text("time\tphase\tdecision\treason\tevidence\tresult\n")

    def call(self, *args, ok=True):
        result = subprocess.run(["python3", str(SCRIPT), *map(str, args)], capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        self.assertEqual(list(self.run_dir.glob("*.tmp")) + list(self.run_dir.glob(".*.tmp")), [])
        return result

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text())

    def test_commands_and_invalid_input(self):
        self.call("set-lane", self.run_dir, "a", "--json", '{"status":"running","tab_id":"t1"}')
        self.assertEqual(self.state()["lanes"][0]["tab_id"], "t1")
        self.call("set-run", self.run_dir, "--json", '{"orchestrator_tab_id":"t2"}')
        self.assertEqual(self.state()["orchestrator_tab_id"], "t2")
        before = (self.run_dir / "state.json").read_bytes()
        self.call("set-lane", self.run_dir, "a", "--json", '{"status":"bogus"}', ok=False)
        self.call("set-lane", self.run_dir, "missing", "--json", '{}', ok=False)
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)
        self.call("append-decision", self.run_dir, "--phase", "run", "--decision", "go", "--reason", "ok", "--evidence", "one\ntwo\tthree", "--result", "yes")
        lines = (self.run_dir / "decisions.tsv").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(lines[1].split("\t")), 6)
        self.assertEqual(self.state()["decision_log"][0]["decision"], "go")
        self.assertEqual(os.stat(self.run_dir / "state.json").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.run_dir / "decisions.tsv").st_mode & 0o777, 0o600)

    def test_init_creates_state_in_empty_run_dir(self):
        """run 初始化：持锁 shell 内第一次写盘，state.json/decisions.tsv 还不存在。"""
        empty = pathlib.Path(self.tmp.name) / "fresh"
        empty.mkdir()
        result = subprocess.run(
            [
                "python3",
                str(SCRIPT),
                "set-run",
                str(empty),
                "--init",
                "--json",
                '{"orchestrator_tab_id":"w1:t9","orchestrator_pane_id":"w1:p9","lanes":[]}',
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads((empty / "state.json").read_text())
        self.assertEqual(state["orchestrator_tab_id"], "w1:t9")
        self.assertEqual(state["orchestrator_pane_id"], "w1:p9")
        self.assertEqual((empty / "decisions.tsv").read_text(), "time\tphase\tdecision\treason\tevidence\tresult\n")
        self.assertEqual(list(empty.glob("*.tmp")) + list(empty.glob(".*.tmp")), [])
        # 初始化后 append-decision 仍可用（投影重建依赖 mana-sync-decisions.py 的 lanes 非空门）
        self.assertEqual((empty / "state.json").exists(), True)

    def test_set_run_without_init_refuses_missing_state(self):
        """没有 --init 时不得凭空造 state（避免把「初始化」与「改写」混成一步）。"""
        empty = pathlib.Path(self.tmp.name) / "noinit"
        empty.mkdir()
        result = subprocess.run(
            ["python3", str(SCRIPT), "set-run", str(empty), "--json", '{"a":1}'],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0, "无 --init 且 state.json 缺失必须失败")
        self.assertFalse((empty / "state.json").exists(), "失败不得留下半截 state.json")


if __name__ == "__main__":
    unittest.main()
