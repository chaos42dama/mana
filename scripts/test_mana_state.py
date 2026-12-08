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


if __name__ == "__main__":
    unittest.main()
