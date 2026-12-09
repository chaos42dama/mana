#!/usr/bin/env python3
"""Drill the canonical run-state writer in an isolated run directory."""
import csv
import json
import os
import pathlib
import shutil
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
        with (self.run_dir / "decisions.tsv").open(newline="") as stream:
            rows = list(csv.reader(stream, delimiter="\t"))
        self.assertEqual(len(rows), 2, "引号内换行仍须是同一决策行")
        self.assertEqual(len(rows[1]), 6)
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
        args = ("append-decision", empty, "--phase", "run", "--decision", "first", "--reason", "ok", "--evidence", "e", "--result", "yes")
        self.call(*args)
        state = json.loads((empty / "state.json").read_text())
        self.assertEqual([entry["decision"] for entry in state["decision_log"]], ["first"])
        self.assertEqual(state["lanes"], [], "初始化态允许空 lanes，首次决策仍须完成投影同步")

    def test_tsv_quotes_and_invalid_existing_rows(self):
        original = {"phase": '"quoted"', "decision": '"quoted" text', "reason": 'a\tb\nc\rd', "evidence": '"a\tb\nnext\r\nlast"', "result": "ok"}
        self.call("append-decision", self.run_dir, *[arg for key, value in original.items() for arg in (f"--{key}", value)])
        with (self.run_dir / "decisions.tsv").open(newline="") as stream:
            rows = list(csv.reader(stream, delimiter="\t", strict=True))
        self.assertEqual(len(rows[1]), 6)
        self.assertEqual(rows[1][1:], [original[key] for key in ("phase", "decision", "reason", "evidence", "result")])
        self.assertEqual(self.state()["decision_log"][0]["decision"], original["decision"])
        self.assertEqual(self.state()["decision_log"][0]["evidence"], original["evidence"])
        tsv = self.run_dir / "decisions.tsv"
        tsv.write_text(tsv.read_text() + '"unclosed\n')
        before = tsv.read_bytes()
        self.call("append-decision", self.run_dir, "--phase", "p", "--decision", "d", "--reason", "r", "--evidence", "e", "--result", "s", ok=False)
        self.assertEqual(tsv.read_bytes(), before)

    def test_sync_failure_recovery_does_not_duplicate_decision(self):
        tools = self.run_dir / "tools"
        tools.mkdir()
        script = tools / "mana-state.py"
        sync = tools / "mana-sync-decisions.py"
        shutil.copyfile(SCRIPT, script)
        sync.write_text('import sys\nsys.exit(2)\n')
        args = ["python3", str(script), "append-decision", str(self.run_dir), "--phase", "run", "--decision", "once", "--reason", "r", "--evidence", "e", "--result", "ok"]
        result = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("勿重复 append-decision", result.stderr)
        self.assertEqual(self.state()["decision_log"], [])
        shutil.copyfile(SCRIPT.with_name("mana-sync-decisions.py"), sync)
        result = subprocess.run(["python3", str(sync), str(self.run_dir)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([x["decision"] for x in self.state()["decision_log"]], ["once"])
        with (self.run_dir / "decisions.tsv").open(newline="") as stream:
            self.assertEqual(len(list(csv.reader(stream, delimiter="\t"))), 2)

    def test_append_without_final_newline(self):
        tsv = self.run_dir / "decisions.tsv"
        tsv.write_text(tsv.read_text().rstrip("\n"))
        self.call("append-decision", self.run_dir, "--phase", "p", "--decision", "d", "--reason", "r", "--evidence", "e", "--result", "s")
        with tsv.open(newline="") as stream:
            self.assertEqual([len(row) for row in csv.reader(stream, delimiter="\t")], [6, 6])
        self.assertEqual(self.state()["decision_log"][0]["decision"], "d")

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
