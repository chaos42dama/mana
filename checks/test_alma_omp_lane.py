#!/usr/bin/env python3
"""alma-omp-lane 离线测试（stdlib unittest，无模型调用、无网络、无真实 pane）。

跑法：
    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s checks -p test_alma_omp_lane.py -v

覆盖：
  - lane spec 校验 / brief（三段式 + 合并 brief 逐字搬入）
  - herdr.space 标签的 space id 归一化（带 hc: 前缀 → 裸 id；非法形态 fail closed）
  - hc run argv 与 env（受信任扩展、默认拒绝、禁止 blanket 批准）
  - preflight 的每一项 fail closed 分支
  - dispatch 的 receipt 闸门（无 receipt / 伪造 / 陈旧 / argv 证据缺失 / send 失败 / 幂等）
  - harvest 的交付契约解析（只认 DONE:/BLOCKED:；剔除 omp 提示句与状态栏残行）
  - verify 的 acceptance 复跑与 head_sha 绑定、脏树拒绝
  - reclaim + audit 的回收与锁检查
  - 源码级不变量（无 landing 命令、send 不得 --force）

真实 omp 端到端不在本套件内：fake-omp 只模拟「写 receipt + 存活」，
不证明真实 omp 会加载守卫扩展（见 README「验证状态」）。
"""

from __future__ import annotations

import ast
import fcntl
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
ORCH = ROOT / "scripts" / "alma_omp_lane.py"
GUARD = ROOT / "extensions" / "omp" / "alma-omp-guard.ts"
FAKE_HC = HERE / "fake" / "fake-hc.py"
FAKE_OMP = HERE / "fake" / "fake-omp.py"
FAKE_BUN = HERE / "fake" / "fake-bun-fail.py"
BUN = shutil.which("bun")

sys.path.insert(0, str(ROOT / "scripts"))
import alma_omp_lane as orch  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


class Base(unittest.TestCase):
    branch = "alma-omp/t-run/lane-a"

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="aol-test-"))
        self.repo = self.tmp / "repo"
        self.lane = self.tmp / "lane"
        self.run_dir = self.tmp / "run"
        self.state_dir = self.tmp / "hc-state"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "alma-omp-test")
        (self.repo / "README.md").write_text("seed\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        git(self.repo, "worktree", "add", "-q", "-b", self.branch, str(self.lane))
        self.env = {
            **os.environ,
            "FAKE_HC_STATE": str(self.state_dir),
            "FAKE_OMP_BIN": str(FAKE_OMP),
        }

    def tearDown(self):
        db = self.state_dir / "terminals.json"
        if db.is_file():
            try:
                terminals = json.loads(db.read_text(encoding="utf-8")).get("terminals", {})
            except json.JSONDecodeError:
                terminals = {}
            for entry in terminals.values():
                pid = entry.get("pid")
                if pid:
                    try:
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError, OSError):
                            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers -------------------------------------------------------
    def spec(self, **over):
        base = {
            "run_id": "t-run",
            "lane_id": "lane-a",
            "attempt": 1,
            "issue": "ipi#826",
            "goal": "把 src/a.txt 里的占位改成实值",
            "context": "由 Alma 经 hc 派发的 omp 工人 lane",
            "instructions": ["只改 allow_paths 内的文件", "完成后按契约交付"],
            "gates": ["acceptance 全绿"],
            "allow_paths": ["src/"],
            "acceptance": ["true"],
            "worktree": str(self.lane),
            "branch": self.branch,
            "max_wall_minutes": 5,
            "bash": False,
            "skills": False,
            "rules": False,
            "brief_delivery": "file",
            "omp": {"extra_flags": []},
        }
        base.update(over)
        return base

    def write_spec(self, **over):
        path = self.tmp / "lane.json"
        path.write_text(json.dumps(self.spec(**over), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def orch(self, *args, env_extra=None, timeout=180):
        env = {**self.env, **(env_extra or {})}
        return subprocess.run(
            [sys.executable, str(ORCH), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )

    def common(self):
        return ["--hc", str(FAKE_HC), "--omp", str(FAKE_OMP), "--bun", BUN or str(FAKE_BUN)]

    def dispatch(self, lane_path, env_extra=None, extra=None):
        args = [
            "dispatch",
            "--lane",
            str(lane_path),
            "--run-dir",
            str(self.run_dir),
            "--owner",
            "test-owner",
            "--execute",
            "--receipt-timeout",
            "6",
            "--poll-interval",
            "0.2",
            *self.common(),
            *(extra or []),
        ]
        return self.orch(*args, env_extra=env_extra)

    def terminals(self):
        db = self.state_dir / "terminals.json"
        if not db.is_file():
            return {}
        return json.loads(db.read_text(encoding="utf-8")).get("terminals", {})

    def sends(self):
        path = self.state_dir / "sends.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- 纯函数


class SpecValidationTests(unittest.TestCase):
    def base(self, **over):
        spec = {
            "run_id": "r1",
            "lane_id": "l1",
            "goal": "g",
            "context": "c",
            "instructions": ["i"],
            "allow_paths": ["src/"],
            "acceptance": ["true"],
            "worktree": "/tmp/x",
            "branch": "alma-omp/r1/l1",
        }
        spec.update(over)
        return spec

    def test_minimal_valid(self):
        self.assertEqual(orch.validate_spec(self.base()), [])

    def test_allow_paths_must_be_relative_and_scoped(self):
        for bad in (["/etc/"], ["../x"], [".git/"], ["node_modules/"], ["~/.ssh/"]):
            problems = orch.validate_spec(self.base(allow_paths=bad))
            self.assertTrue(problems, bad)

    def test_allow_paths_empty_fails_closed(self):
        self.assertTrue(orch.validate_spec(self.base(allow_paths=[])))

    def test_acceptance_must_not_publish(self):
        for bad in ("git push origin main", "gh pr create --fill", "curl https://x", "rm -rf /", "alma send hi"):
            problems = orch.validate_spec(self.base(acceptance=[bad]))
            self.assertTrue(problems, bad)

    def test_extra_flags_allowlist(self):
        self.assertEqual(orch.validate_spec(self.base(omp={"extra_flags": ["--model=x/y"]})), [])
        for bad in ("--auto-approve", "--yolo", "--extension", "--add-dir", "--skills", "--print"):
            problems = orch.validate_spec(self.base(omp={"extra_flags": [bad]}))
            self.assertTrue(problems, bad)

    def test_protected_branch_rejected(self):
        for bad in ("main", "master", "develop", "release/1.0"):
            self.assertTrue(orch.validate_spec(self.base(branch=bad)), bad)

    def test_attempt2_requires_verbatim_previous(self):
        problems = orch.validate_spec(self.base(attempt=2))
        self.assertTrue(any("previous" in p for p in problems))
        good = self.base(
            attempt=2,
            previous={
                "final_status_line": "BLOCKED: 需要扩权",
                "failed_acceptance_output": "FAIL: boom",
                "head_sha": "abc123",
            },
        )
        self.assertEqual(orch.validate_spec(good), [])


class BriefTests(unittest.TestCase):
    def spec(self, **over):
        spec = {
            "run_id": "r1",
            "lane_id": "l1",
            "attempt": 1,
            "goal": "GOAL-TEXT",
            "context": "CONTEXT-TEXT",
            "instructions": ["STEP-ONE", "STEP-TWO"],
            "allow_paths": ["src/", "docs/*.md"],
            "acceptance": ["python3 -m unittest -q"],
            "worktree": "/tmp/x",
            "branch": "alma-omp/r1/l1",
        }
        spec.update(over)
        return spec

    def test_three_part_structure_and_contract(self):
        brief = orch.build_brief(self.spec())
        for needle in ("## goal", "GOAL-TEXT", "## context", "CONTEXT-TEXT", "## instructions", "STEP-ONE"):
            self.assertIn(needle, brief)
        self.assertIn("DONE:", brief)
        self.assertIn("BLOCKED:", brief)
        self.assertIn("QUESTION:", brief)
        self.assertIn("RECOMMENDED:", brief)
        self.assertIn("src/, docs/*.md", brief)
        self.assertIn("不得 push", brief)

    def test_bash_state_is_stated(self):
        self.assertIn("已禁用", orch.build_brief(self.spec()))
        self.assertIn("已开启", orch.build_brief(self.spec(bash=True)))

    def test_delivery_contract_states_one_field_per_line(self):
        brief = orch.build_brief(self.spec())
        self.assertIn("一行一字段", brief)
        self.assertIn("字段名与值必须同一行", brief)
        self.assertIn("changed_files: docs/NOTE.md", brief)
        self.assertIn("checks: ", brief)
        # bash 禁用 → 必填 changed_files + checks；bash 开启 → starting_sha + checks
        self.assertIn("必填字段：`changed_files`、`checks`", brief)
        bash_brief = orch.build_brief(self.spec(bash=True))
        self.assertIn("必填字段：`starting_sha`、`checks`", bash_brief)

    def test_brief_never_emits_a_bare_status_line(self):
        """brief 里不能出现剥离缩进后以 DONE:/BLOCKED: 开头的行（否则被回显到屏上会冒充状态行）。"""
        for brief in (orch.build_brief(self.spec()), orch.build_brief(self.spec(bash=True))):
            for line in brief.splitlines():
                self.assertFalse(line.strip().startswith(("DONE:", "BLOCKED:")), line)

    def test_merged_brief_carries_previous_verbatim(self):
        spec = self.spec(
            attempt=2,
            previous={
                "final_status_line": "BLOCKED: 需要扩权到 docs/",
                "failed_acceptance_output": "FAIL: test_x\nAssertionError: 1 != 2",
                "head_sha": "deadbeef",
                "follow_up_instructions": ["只补 docs/ 那一处"],
                "decisions": ["保持 src/ 不动"],
            },
        )
        brief = orch.build_brief(spec)
        self.assertIn("BLOCKED: 需要扩权到 docs/", brief)
        self.assertIn("FAIL: test_x\nAssertionError: 1 != 2", brief)
        self.assertIn("deadbeef", brief)
        self.assertIn("只补 docs/ 那一处", brief)
        self.assertIn("保持 src/ 不动", brief)


class ArgvTests(unittest.TestCase):
    def spec(self, **over):
        spec = {
            "run_id": "r1",
            "lane_id": "l1",
            "attempt": 1,
            "goal": "g",
            "context": "c",
            "instructions": ["i"],
            "allow_paths": ["src/"],
            "acceptance": ["true"],
            "worktree": "/tmp/lane",
            "branch": "alma-omp/r1/l1",
        }
        spec.update(over)
        return spec

    def argv(self, **over):
        return orch.build_hc_argv(self.spec(**over), pathlib.Path("/tmp/run"), GUARD, "hc")

    def test_trusted_extension_and_env(self):
        argv = self.argv()
        # 带值 flag 用 `--flag=value`（与本机 `omp --help` 文档写法一致）
        self.assertIn(f"--trusted-extension={GUARD}", argv)
        self.assertTrue(GUARD.is_absolute())
        for key in (
            "ALMA_OMP_WORKER=1",
            "ALMA_OMP_RUN_ID=r1",
            "ALMA_OMP_LANE_ID=l1",
            "ALMA_OMP_ATTEMPT=1",
            "ALMA_OMP_LANE_ALLOW_PATHS=src/",
            "ALMA_OMP_ALLOW_BASH=0",
        ):
            self.assertIn(key, argv)

    def test_no_blanket_approval_or_ambient_extension_flags(self):
        argv = self.argv()
        for banned in ("--auto-approve", "--yolo", "--approval-mode", "--extension", "-e", "--hook", "--plugin-dir"):
            self.assertNotIn(banned, argv)
        self.assertNotIn("--force", argv)

    def test_pane_survives_orchestrator_exit(self):
        argv = self.argv()
        self.assertIn("--no-parent", argv)
        self.assertIn("--outlive-parent", argv)
        self.assertIn("--bg", argv)

    def test_hermetic_defaults_and_budget(self):
        argv = self.argv(max_wall_minutes=7)
        self.assertIn("--no-skills", argv)
        self.assertIn("--no-rules", argv)
        self.assertIn("--no-context-files", argv, "默认关掉 AGENTS.md/CLAUDE.md 注入，brief 是唯一指令源")
        self.assertIn("--max-time=420", argv)
        self.assertIn("--session-dir=/tmp/run/session", argv)
        self.assertNotIn("--no-skills", self.argv(skills=True))
        self.assertNotIn("--no-context-files", self.argv(context_files=True))

    def test_forbidden_extra_flag_raises(self):
        with self.assertRaises(orch.Fail):
            orch.build_omp_flags(self.spec(omp={"extra_flags": ["--auto-approve"]}), pathlib.Path("/tmp/run"), GUARD)

    def test_terminal_name_is_hc_safe(self):
        name = orch.terminal_name(self.spec(run_id="R" * 40, lane_id="L" * 40, attempt=12))
        self.assertLessEqual(len(name), 32)
        self.assertRegex(name, r"^[a-z0-9_-]+$")


class DeliveryParseTests(unittest.TestCase):
    def test_done_with_required_fields(self):
        text = "DONE: 改完\nstarting_sha: abc\ncommit_shas: def\nchanged_files: src/a.txt\nchecks: true\nblockers: none\n"
        parsed = orch.parse_delivery(text)
        self.assertEqual(parsed["verdict"], "done")
        self.assertEqual(parsed["fields"]["starting_sha"], "abc")

    def test_done_missing_fields_is_unparsed(self):
        parsed = orch.parse_delivery("DONE: 改完\ncommit_shas: def\n")
        self.assertEqual(parsed["verdict"], "unparsed")

    def test_blocked_requires_question_and_recommended(self):
        good = orch.parse_delivery("BLOCKED: 需要扩权\nQUESTION: 是否允许改 docs/?\nRECOMMENDED: 允许\n")
        self.assertEqual(good["verdict"], "blocked")
        bad = orch.parse_delivery("BLOCKED: 需要扩权\nQUESTION: 是否允许改 docs/?\n")
        self.assertEqual(bad["verdict"], "unparsed")

    def test_natural_language_is_not_accepted(self):
        parsed = orch.parse_delivery("我已经完成了所有工作，一切正常。")
        self.assertEqual(parsed["verdict"], "none")

    def test_tui_chrome_and_ansi_are_stripped(self):
        text = "\x1b[32m│\x1b[0m DONE: ok\n│ starting_sha: abc\n│ checks: true\n"
        parsed = orch.parse_delivery(text)
        self.assertEqual(parsed["verdict"], "done")

    def test_last_status_line_wins(self):
        text = "BLOCKED: 早先的\nQUESTION: q\nRECOMMENDED: r\nDONE: 之后又完成了\nstarting_sha: abc\nchecks: true\n"
        self.assertEqual(orch.parse_delivery(text)["verdict"], "done")


class DeliveryParseFixtureTests(unittest.TestCase):
    """真实 omp 产出（2026-12-27 端到端）暴露的解析不兼容：标签独占一行 / 标签带括号 / 列表项值。"""

    def setUp(self):
        self.fixture = (HERE / "fixtures" / "real-worker-delivery.txt").read_text(encoding="utf-8")

    def test_real_worker_output_parses_as_done(self):
        parsed = orch.parse_delivery(self.fixture, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertEqual(parsed["status_line"], "DONE: lane-ok 已写入 docs/NOTE.md（唯一改动，工作树仅此一处新增文件）。")
        fields = parsed["fields"]
        self.assertIn("docs/NOTE.md", fields["changed_files"])
        self.assertNotEqual(fields["changed_files"].strip(), "")
        self.assertIn("python3 -c", fields["checks"])
        self.assertIn("git status --porcelain", fields["checks"])

    def test_real_worker_output_tui_chrome_is_not_a_field_value(self):
        parsed = orch.parse_delivery(self.fixture, require=("changed_files", "checks"))
        fields = parsed["fields"]
        self.assertEqual(fields["blockers"], "无")
        self.assertNotIn("routing group", json.dumps(fields, ensure_ascii=False))
        self.assertNotIn("200K", json.dumps(fields, ensure_ascii=False))

    def test_label_on_own_line_with_value_below(self):
        text = "DONE: 好了\nchanged_files:\n - src/a.py\n - src/b.py\nchecks: pytest -q\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertIn("src/a.py", parsed["fields"]["changed_files"])
        self.assertIn("src/b.py", parsed["fields"]["changed_files"])

    def test_label_with_parenthetical_suffix(self):
        text = "DONE: 好了\nchanged_files（唯一改动）:\n - src/a.py\nchecks（bash 已禁用，交编排者复跑）:\n 1. pytest -q → 预期退出码 0\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertEqual(parsed["field_order"][:2], ["changed_files", "checks"])
        self.assertIn("src/a.py", parsed["fields"]["changed_files"])
        self.assertIn("pytest -q", parsed["fields"]["checks"])

    def test_multiline_prose_value_is_merged(self):
        text = "DONE: 好了\nchanged_files: src/a.py\nchecks:\n 第一条命令\n 第二条命令\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertIn("第一条命令", parsed["fields"]["checks"])
        self.assertIn("第二条命令", parsed["fields"]["checks"])

    def test_present_but_empty_field_is_missing(self):
        text = "DONE: 好了\nchanged_files:\nchecks: pytest -q\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "unparsed")
        self.assertIn("changed_files", parsed["missing"])
        self.assertEqual(parsed["fields"]["changed_files"], "", "字段存在但为空：值必须是空串且仍算缺失")
        self.assertIn("changed_files", parsed["empty_fields"])
        self.assertIn("为空", parsed["reason"])

    def test_whitespace_only_field_is_missing(self):
        text = "DONE: 好了\nchanged_files:    \nchecks: pytest -q\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "unparsed")
        self.assertIn("changed_files", parsed["missing"])

    def test_without_status_line_is_none(self):
        text = "已经完成啦，changed_files: src/a.py\nchecks: pytest -q\n"
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "none")
        self.assertEqual(parsed["fields"], {})

    def test_bash_off_requires_changed_files_not_starting_sha(self):
        parsed = orch.parse_delivery(self.fixture, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done")
        self.assertNotIn("starting_sha", parsed["fields"])


class SpaceNormalizationTests(unittest.TestCase):
    """真实派发暴露的缺陷：spec 里写带前缀的 space 时，Alma 会再拼一次前缀，另开工作区。

    实测：spec.space = "hc:spbed925a7e99c19b5467eb536a4ff07e6" 被原样拼成
    `--label herdr.space=hc:spbed...`，Alma 里出现新工作区 `hc:hc:spbed...`（标题 wt），
    本该加入的 `hc:spbed...`（mana）仍是 0 chats。
    """

    BARE = "spbed925a7e99c19b5467eb536a4ff07e6"
    PREFIXED = "hc:" + BARE

    def spec(self, **over):
        spec = {
            "run_id": "r1",
            "lane_id": "l1",
            "goal": "g",
            "context": "c",
            "instructions": ["i"],
            "allow_paths": ["src/"],
            "acceptance": ["true"],
            "worktree": "/tmp/lane",
            "branch": "alma-omp/r1/l1",
        }
        spec.update(over)
        return spec

    def test_prefixed_and_bare_space_are_accepted(self):
        for raw in (self.PREFIXED, "HC:" + self.BARE, self.BARE, "  " + self.PREFIXED + "  "):
            with self.subTest(raw=raw):
                self.assertEqual(orch.validate_spec(self.spec(space=raw)), [])
                bare, problems = orch.normalize_space(raw)
                self.assertEqual(problems, [])
                self.assertEqual(bare, self.BARE)

    def test_illegal_space_fails_closed(self):
        for raw in ("spZZZ", "spABC", "mana", self.PREFIXED + ":x", "hc:hc:" + self.BARE, "", "   ", 123, None, ["x"]):
            with self.subTest(raw=raw):
                problems = orch.validate_spec(self.spec(space=raw))
                self.assertTrue(problems, raw)
                self.assertTrue(any("space" in problem for problem in problems), problems)

    def test_absent_space_is_fine(self):
        self.assertEqual(orch.validate_spec(self.spec()), [])
        self.assertIsNone(orch.space_audit(self.spec()))

    def test_label_uses_bare_id(self):
        argv = orch.build_hc_argv(self.spec(space=self.PREFIXED), pathlib.Path("/tmp/run"), GUARD, "hc")
        space_labels = [token for token in argv if token.startswith("herdr.space=")]
        self.assertEqual(space_labels, [f"herdr.space={self.BARE}"], "标签值必须是裸 id，不能带 hc: 前缀")
        self.assertNotIn(f"herdr.space={self.PREFIXED}", argv)

    def test_build_argv_refuses_illegal_space(self):
        with self.assertRaises(orch.Fail):
            orch.build_hc_argv(self.spec(space="spZZZ"), pathlib.Path("/tmp/run"), GUARD, "hc")

    def test_audit_records_before_and_after(self):
        audit = orch.space_audit(self.spec(space=self.PREFIXED))
        self.assertEqual(audit["raw"], self.PREFIXED)
        self.assertEqual(audit["normalized"], self.BARE)
        self.assertEqual(audit["problems"], [])


class OmpResidueFilterTests(unittest.TestCase):
    """第二轮真实 harvest 暴露的缺陷：omp 的界面提示句被并进了最后一个字段的值。"""

    def setUp(self):
        self.fixture = (HERE / "fixtures" / "real-worker-delivery-round2.txt").read_text(encoding="utf-8")

    def test_round2_hint_is_not_a_field_value(self):
        parsed = orch.parse_delivery(self.fixture, require=("starting_sha", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        fields = parsed["fields"]
        self.assertNotIn("Read brief.txt and execute instructions", fields.get("t", ""))
        self.assertNotIn("execute instructions", json.dumps(fields, ensure_ascii=False))
        # 第二轮真正的交付字段仍要抽对
        self.assertEqual(fields["starting_sha"], "3f9c1d2e4b5a67890abcdef1234567890abcdef12")
        self.assertIn("scripts/alma_omp_lane.py", fields["changed_files"])
        self.assertIn("checks/test_alma_omp_lane.py", fields["changed_files"])
        self.assertIn("unittest discover", fields["checks"])
        self.assertEqual(fields["blockers"], "无")
        # TUI 残行不得混进任何字段
        self.assertNotIn("routing group", json.dumps(fields, ensure_ascii=False))
        self.assertNotIn("200K", json.dumps(fields, ensure_ascii=False))

    def test_round2_status_row_is_not_a_field_value(self):
        parsed = orch.parse_delivery(self.fixture, require=("starting_sha", "checks"))
        self.assertNotIn("tok this turn", json.dumps(parsed["fields"], ensure_ascii=False))

    def test_hint_appended_to_the_same_line_is_stripped(self):
        text = (
            "DONE: 好了\n"
            "starting_sha: abc\n"
            "checks: pytest -q\n"
            "t: 8.8s · 1.1K tok this turn; Read brief.txt and execute instructions\n"
        )
        parsed = orch.parse_delivery(text, require=("starting_sha", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertNotIn("execute instructions", parsed["fields"].get("t", ""))

    def test_worker_prose_is_not_deleted(self):
        """反例：工人自己写的正文里出现 read/execute 字样时不得被当成界面残留删掉。"""
        text = (
            "DONE: 好了\n"
            "starting_sha: abc\n"
            "changed_files: src/a.py\n"
            "checks: pytest -q\n"
            "notes: Read src/config.py and executed the plan from the brief.\n"
            "extra: 我读了 brief.txt 并按说明执行了改动。\n"
        )
        parsed = orch.parse_delivery(text, require=("changed_files", "checks"))
        self.assertEqual(parsed["verdict"], "done", parsed)
        self.assertIn("Read src/config.py and executed the plan from the brief.", parsed["fields"]["notes"])
        self.assertIn("我读了 brief.txt 并按说明执行了改动。", parsed["fields"]["extra"])

    def test_required_field_empty_after_stripping_is_unparsed(self):
        """剔除后必填字段变空 → 仍判 unparsed（fail closed）。"""
        text = "DONE: 好了\nstarting_sha: abc\nchecks: 200K tokens left\n"
        parsed = orch.parse_delivery(text, require=("starting_sha", "checks"))
        self.assertEqual(parsed["verdict"], "unparsed")
        self.assertIn("checks", parsed["missing"])
        self.assertEqual(parsed["fields"]["checks"], "")

    def test_residue_rules_are_narrow(self):
        """规则不能过宽：普通正文行不得被误判成界面残留。"""
        for line in (
            "python3 -m unittest discover -s checks → 退出码 0",
            "3 files changed, 1 test added",
            "docs/NOTE.md（内容：一行 lane-ok）",
            "第一，我改了 src/a.py",
        ):
            with self.subTest(line=line):
                self.assertIsNone(orch.is_omp_residue(line))


class GuardSelfTestTests(unittest.TestCase):
    @unittest.skipUnless(BUN, "需要 bun")
    def test_real_guard_selftest_passes(self):
        proc = subprocess.run(
            [BUN, str(GUARD)],
            capture_output=True,
            text=True,
            env={**os.environ, "ALMA_OMP_GUARD_SELFTEST": "1"},
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("selftest OK", proc.stdout)


class StaticInvariantTests(unittest.TestCase):
    def setUp(self):
        self.src = ORCH.read_text(encoding="utf-8")
        self.tree = ast.parse(self.src)

    def _string_constants(self, nodes):
        for node in nodes:
            for child in ast.walk(node):
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    yield child.value

    def test_no_landing_commands(self):
        """编排器源码里不得出现 landing 命令。

        用 AST 的字符串常量判定而不是裸子串：ACCEPTANCE_DENY 拒绝表里必须写出
        `git push` 这类字面量才能拦住 lane spec，裸子串检查会把它误判成「编排器自己会 push」。
        注释/文档字符串不参与判定。
        """
        banned = ("git push", "pr create", "pr merge", "git merge", "git rebase", "git tag")
        # 拒绝表 ACCEPTANCE_DENY 必须写出这些字面量才能拦住 lane spec，所以它是唯一豁免处；
        # 下一条测试负责证明拒绝表仍然拦得住（防止有人靠删拒绝表来让本测试变绿）。
        deny_table_strings = set()
        for node in self.tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "ACCEPTANCE_DENY" for t in node.targets):
                deny_table_strings = set(self._string_constants([node.value]))
        self.assertTrue(deny_table_strings, "找不到 ACCEPTANCE_DENY 拒绝表")
        code_nodes = [
            node
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.If, ast.For, ast.While, ast.Try, ast.With))
        ]
        # 只看执行体语句，跳过 docstring
        offenders = []
        for node in code_nodes:
            body = getattr(node, "body", None)
            if not isinstance(body, list):
                continue
            for stmt in body:
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    continue  # docstring
                if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == "ACCEPTANCE_DENY" for t in stmt.targets):
                    continue  # 拒绝表本身豁免
                for value in self._string_constants([stmt]):
                    for word in banned:
                        if word in value:
                            offenders.append((word, value[:80]))
        self.assertEqual(offenders, [], f"源码字符串常量里出现 landing 命令：{offenders}")

    def test_deny_table_still_blocks_landing(self):
        """拒绝表本身必须仍然拦得住 landing 命令（防止为了让上面那条测试通过而把拒绝表删掉）。"""
        problems = orch.validate_spec(
            {
                "run_id": "r1",
                "lane_id": "l1",
                "attempt": 1,
                "goal": "g",
                "context": "c",
                "instructions": ["i"],
                "allow_paths": ["src/"],
                "acceptance": ["git push origin main"],
                "worktree": "/tmp/lane",
                "branch": "alma-omp/r1/l1",
            }
        )
        self.assertTrue(any("acceptance" in problem for problem in problems), problems)

    def test_send_force_guard_is_present_and_unique(self):
        self.assertEqual(self.src.count('"--force"'), 1)
        self.assertIn('if "--force" in send_argv', self.src)

    def test_receipt_gate_precedes_send(self):
        dispatch = self.src.split("def cmd_dispatch", 1)[1]
        self.assertLess(dispatch.index("validate_receipt("), dispatch.index('"send"'))


# --------------------------------------------------------------------------- 集成（fake hc + fake omp）


class PreflightTests(Base):
    @unittest.skipUnless(BUN, "需要 bun")
    def test_happy_path_all_ok(self):
        lane = self.write_spec()
        proc = self.orch("preflight", "--lane", str(lane), "--run-dir", str(self.run_dir), *self.common())
        report = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(report["ok"])
        ids = {item["id"] for item in report["checks"]}
        self.assertLessEqual(
            {"spec", "guard-file", "guard-selftest", "omp-flags", "worktree-isolated", "clean-tree", "run-dir-outside-worktree"},
            ids,
        )

    @unittest.skipUnless(BUN, "需要 bun")
    def test_dirty_tree_fails(self):
        (self.lane / "src").mkdir()
        (self.lane / "src" / "a.txt").write_text("dirty\n", encoding="utf-8")
        lane = self.write_spec()
        proc = self.orch("preflight", "--lane", str(lane), "--run-dir", str(self.run_dir), *self.common())
        report = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "clean-tree")["ok"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_primary_checkout_is_not_isolated(self):
        # 主检出必须真的被 isolation 检查拦下：所以先把主检出切到一个非受保护分支
        # （否则会先被 spec 校验的「受保护分支」拒掉，isolation 检查根本不会执行）。
        git(self.repo, "checkout", "-q", "-b", "alma-omp/t-run/primary")
        lane = self.write_spec(worktree=str(self.repo), branch="alma-omp/t-run/primary")
        proc = self.orch("preflight", "--lane", str(lane), "--run-dir", str(self.run_dir), *self.common())
        report = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        checks = {item["id"]: item for item in report["checks"]}
        self.assertIn("worktree-isolated", checks, "isolation 检查必须被执行到")
        self.assertFalse(checks["worktree-isolated"]["ok"])
        self.assertTrue(checks["spec"]["ok"], "spec 本身应合法，失败必须来自 isolation")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_run_dir_inside_worktree_fails(self):
        lane = self.write_spec()
        proc = self.orch(
            "preflight",
            "--lane",
            str(lane),
            "--run-dir",
            str(self.lane / "run"),
            *self.common(),
        )
        report = json.loads(proc.stdout)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "run-dir-outside-worktree")["ok"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_preexisting_receipt_fails(self):
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "guard-receipt.json").write_text("{}", encoding="utf-8")
        lane = self.write_spec()
        proc = self.orch("preflight", "--lane", str(lane), "--run-dir", str(self.run_dir), *self.common())
        report = json.loads(proc.stdout)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "receipt-absent")["ok"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_omp_help_without_trusted_extension_fails(self):
        lane = self.write_spec()
        proc = self.orch(
            "preflight",
            "--lane",
            str(lane),
            "--run-dir",
            str(self.run_dir),
            *self.common(),
            env_extra={"FAKE_OMP_HELP": "usage: omp [options]\n  --session-dir <path>\n  --max-time <s>\n  --no-skills\n  --no-rules\n"},
        )
        report = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL)
        detail = next(item for item in report["checks"] if item["id"] == "omp-flags")["detail"]
        self.assertIn("--trusted-extension", detail)

    @unittest.skipUnless(BUN, "需要 bun")
    def test_missing_guard_file_fails(self):
        lane = self.write_spec()
        proc = self.orch(
            "preflight",
            "--lane",
            str(lane),
            "--run-dir",
            str(self.run_dir),
            "--hc",
            str(FAKE_HC),
            "--omp",
            str(FAKE_OMP),
            "--bun",
            BUN,
            "--guard",
            str(self.tmp / "nope.ts"),
        )
        report = json.loads(proc.stdout)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "guard-file")["ok"])

    def test_guard_selftest_failure_fails_closed(self):
        lane = self.write_spec()
        proc = self.orch(
            "preflight",
            "--lane",
            str(lane),
            "--run-dir",
            str(self.run_dir),
            "--hc",
            str(FAKE_HC),
            "--omp",
            str(FAKE_OMP),
            "--bun",
            str(FAKE_BUN),
        )
        report = json.loads(proc.stdout)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "guard-selftest")["ok"])

    def test_silent_pass_bun_still_fails(self):
        lane = self.write_spec()
        proc = self.orch(
            "preflight",
            "--lane",
            str(lane),
            "--run-dir",
            str(self.run_dir),
            "--hc",
            str(FAKE_HC),
            "--omp",
            str(FAKE_OMP),
            "--bun",
            str(FAKE_BUN),
            env_extra={"FAKE_BUN_MODE": "silent-pass"},
        )
        report = json.loads(proc.stdout)
        self.assertFalse(next(item for item in report["checks"] if item["id"] == "guard-selftest")["ok"])


class DispatchTests(Base):
    @unittest.skipUnless(BUN, "需要 bun")
    def test_happy_path(self):
        lane = self.write_spec()
        proc = self.dispatch(lane)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = self.state()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["guard"]["receipt"]["schema"], orch.GUARD_SCHEMA)
        self.assertTrue((self.run_dir / "brief.txt").is_file())
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertFalse(sends[0]["force"])
        self.assertIn("brief.txt", sends[0]["text"])
        self.assertEqual(len(self.terminals()), 1)

    @unittest.skipUnless(BUN, "需要 bun")
    def test_no_receipt_fails_closed_and_reclaims(self):
        lane = self.write_spec()
        proc = self.dispatch(lane, env_extra={"FAKE_OMP_NO_RECEIPT": "1"})
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertEqual(self.sends(), [], "没有 receipt 绝不能投递 brief")
        state = self.state()
        self.assertEqual(state["status"], "blocked")
        self.assertTrue(state["terminal"]["reclaimed"])
        self.assertEqual(self.terminals(), {}, "pane 必须被回收")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_forged_receipts_are_rejected(self):
        for forge in ("pid", "sha", "cwd", "lane", "schema", "allow", "stale"):
            with self.subTest(forge=forge):
                self.setUp()
                try:
                    lane = self.write_spec()
                    proc = self.dispatch(lane, env_extra={"FAKE_OMP_FORGE": forge})
                    self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
                    self.assertEqual(self.sends(), [], f"{forge} 伪造 receipt 不得放行")
                    self.assertTrue(self.state()["terminal"]["reclaimed"])
                finally:
                    self.tearDown()

    @unittest.skipUnless(BUN, "需要 bun")
    def test_missing_argv_evidence_is_rejected(self):
        lane = self.write_spec()
        proc = self.dispatch(lane, env_extra={"FAKE_HC_STRIP_GUARD_ARGV": "1"})
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertEqual(self.sends(), [])
        self.assertIn("argv", proc.stdout)

    @unittest.skipUnless(BUN, "需要 bun")
    def test_send_failure_reclaims(self):
        lane = self.write_spec()
        proc = self.dispatch(lane, env_extra={"FAKE_HC_SEND_FAIL": "1"})
        self.assertEqual(proc.returncode, orch.EXIT_FAIL)
        self.assertEqual(self.state()["status"], "blocked")
        self.assertEqual(self.terminals(), {})

    @unittest.skipUnless(BUN, "需要 bun")
    def test_idempotent_second_dispatch(self):
        lane = self.write_spec()
        first = self.dispatch(lane)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        reclaim = self.orch("reclaim", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(reclaim.returncode, 0, reclaim.stdout + reclaim.stderr)
        (self.run_dir / "guard-receipt.json").unlink()
        before = len(self.terminals())
        second = self.dispatch(lane)
        self.assertEqual(second.returncode, orch.EXIT_FAIL)
        self.assertIn("幂等拒绝", second.stderr)
        self.assertEqual(len(self.terminals()), before, "幂等拒绝不得新建 pane")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_preflight_failure_creates_no_pane(self):
        (self.lane / "dirty.txt").write_text("x\n", encoding="utf-8")
        lane = self.write_spec()
        proc = self.dispatch(lane)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL)
        self.assertEqual(self.terminals(), {})
        self.assertEqual(self.sends(), [])


class SpaceDispatchTests(Base):
    """space 归一化的端到端回归：标签值必须是裸 id，且归一化前后记进 state。"""

    BARE = "spbed925a7e99c19b5467eb536a4ff07e6"
    PREFIXED = "hc:" + BARE

    @unittest.skipUnless(BUN, "需要 bun")
    def test_dispatch_normalizes_space_label(self):
        lane = self.write_spec(space=self.PREFIXED)
        proc = self.dispatch(lane)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = self.state()
        self.assertEqual(state["space"]["raw"], self.PREFIXED)
        self.assertEqual(state["space"]["normalized"], self.BARE)
        self.assertEqual(state["space"]["problems"], [])
        labels = list(self.terminals().values())[0]["labels"]
        self.assertEqual(labels["herdr.space"], self.BARE, "Alma 会再拼一次前缀，标签必须是裸 id")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_illegal_space_refuses_dispatch(self):
        lane = self.write_spec(space="not-a-space")
        proc = self.dispatch(lane)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertEqual(self.terminals(), {}, "非法 space 不得开 pane")
        self.assertEqual(self.sends(), [])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_plan_output_shows_normalization(self):
        lane = self.write_spec(space=self.PREFIXED)
        proc = self.orch("plan", "--lane", str(lane), "--run-dir", str(self.run_dir), *self.common())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        plan = json.loads(proc.stdout)
        self.assertEqual(plan["space"]["raw"], self.PREFIXED)
        self.assertEqual(plan["space"]["normalized"], self.BARE)
        space_labels = [token for token in plan["hc_argv"] if token.startswith("herdr.space=")]
        self.assertEqual(space_labels, [f"herdr.space={self.BARE}"])


class HarvestVerifyTests(Base):
    def write_screen(self, text, name="aol-t-run-lane-a-a1"):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / f"screen-{name}.txt").write_text(text, encoding="utf-8")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_harvest_done_and_verify_pass(self):
        lane = self.write_spec(acceptance=["true"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.write_screen("DONE: 改完\nstarting_sha: abc\ncommit_shas: def\nchanged_files: src/a.txt\nchecks: true\nblockers: none\n")
        harvest = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(harvest.returncode, 0, harvest.stdout + harvest.stderr)
        delivery = json.loads(harvest.stdout)
        self.assertEqual(delivery["verdict"], "done")
        self.assertTrue(pathlib.Path(delivery["evidence"]).is_file())

        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        verification = json.loads(verify.stdout)
        self.assertEqual(verification["verdict"], "pass")
        self.assertEqual(len(verification["head_sha"]), 40)
        self.assertEqual(self.state()["status"], "verified")
        self.assertTrue(verification["tree_clean"])
        self.assertTrue(verification["head_sha_bound"])
        self.assertEqual(verification["acceptance"]["verdict"], "pass")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_harvest_rejects_natural_language(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.write_screen("我已经完成了全部工作。\n")
        harvest = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(harvest.returncode, orch.EXIT_FAIL)
        self.assertEqual(json.loads(harvest.stdout)["verdict"], "none")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_fail_records_evidence(self):
        lane = self.write_spec(acceptance=["false"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL)
        verification = json.loads(verify.stdout)
        self.assertEqual(verification["verdict"], "fail")
        self.assertEqual(verification["checks"][0]["rc"], 1)
        self.assertTrue(pathlib.Path(verification["checks"][0]["log"]).is_file())
        self.assertEqual(self.state()["status"], "failed")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_real_lane_shape_harvest_then_verify_reports_dirty(self):
        """真实 lane 的形状：工人产出被收割为 done；工作树脏时 verify 仍复跑 acceptance 并分开报告。"""
        fixture = (HERE / "fixtures" / "real-worker-delivery.txt").read_text(encoding="utf-8")
        lane = self.write_spec(allow_paths=["docs/"], acceptance=["grep -q lane-ok docs/NOTE.md"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.lane / "docs").mkdir()
        (self.lane / "docs" / "NOTE.md").write_text("lane-ok\n", encoding="utf-8")
        self.write_screen(fixture)
        harvest = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(harvest.returncode, 0, harvest.stdout + harvest.stderr)
        delivery = json.loads(harvest.stdout)
        self.assertEqual(delivery["verdict"], "done")
        self.assertIn("docs/NOTE.md", delivery["fields"]["changed_files"])
        self.assertEqual(delivery["missing"], [])

        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        report = json.loads(verify.stdout)
        self.assertTrue(report["acceptance_passed"])
        self.assertFalse(report["tree_clean"])
        self.assertFalse(report["head_sha_bound"])
        self.assertIsNone(report["head_sha"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_round2_delivery_harvest_has_no_ui_residue(self):
        """第二轮真实 harvest 的形状：omp 提示句不得混进字段值，交付字段仍要抽对。"""
        fixture = (HERE / "fixtures" / "real-worker-delivery-round2.txt").read_text(encoding="utf-8")
        lane = self.write_spec(bash=True)
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.write_screen(fixture)
        harvest = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(harvest.returncode, 0, harvest.stdout + harvest.stderr)
        delivery = json.loads(harvest.stdout)
        self.assertEqual(delivery["verdict"], "done", harvest.stdout)
        self.assertEqual(delivery["missing"], [])
        self.assertNotIn("Read brief.txt and execute instructions", json.dumps(delivery["fields"], ensure_ascii=False))
        self.assertIn("scripts/alma_omp_lane.py", delivery["fields"]["changed_files"])
        self.assertIn("3f9c1d2e4b5a67890abcdef1234567890abcdef12", delivery["fields"]["starting_sha"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_refuses_dirty_tree(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.lane / "leftover.txt").write_text("x\n", encoding="utf-8")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL)
        report = json.loads(verify.stdout)
        self.assertEqual(report["stage"], "clean-tree")
        self.assertFalse(report["tree_clean"])
        self.assertFalse(report["head_sha_bound"])
        self.assertIsNone(report["head_sha"])
        self.assertNotEqual(self.state()["status"], "verified", "脏树不得被写成已验收")
        self.assertIn("leftover.txt", self.state()["dirty_evidence"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_runs_acceptance_even_when_tree_is_dirty(self):
        """工作树脏时 acceptance 仍必须被复跑并单独报告（不能静默跳过）。"""
        lane = self.write_spec(acceptance=["true"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.lane / "leftover.txt").write_text("x\n", encoding="utf-8")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        report = json.loads(verify.stdout)
        self.assertEqual(report["acceptance"]["verdict"], "pass")
        self.assertTrue(report["acceptance_passed"])
        self.assertEqual(len(report["acceptance"]["checks"]), 1)
        self.assertEqual(report["acceptance"]["checks"][0]["rc"], 0)
        self.assertTrue(pathlib.Path(report["acceptance"]["checks"][0]["log"]).is_file())
        # 三件事必须分别报告：acceptance 通过、工作树不洁净、未绑定 head_sha
        self.assertFalse(report["tree_clean"])
        self.assertFalse(report["head_sha_bound"])
        self.assertEqual(self.state()["verification"]["acceptance"]["verdict"], "pass")
        self.assertFalse(self.state()["verification"]["head_sha_bound"])
        self.assertTrue(any("工作树脏" in item for item in self.state()["blockers"]))

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_reports_acceptance_failure_on_dirty_tree(self):
        lane = self.write_spec(acceptance=["false"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.lane / "leftover.txt").write_text("x\n", encoding="utf-8")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL)
        report = json.loads(verify.stdout)
        self.assertEqual(report["acceptance"]["verdict"], "fail")
        self.assertFalse(report["acceptance_passed"])
        self.assertFalse(report["tree_clean"])
        self.assertFalse(report["head_sha_bound"])


class ReclaimAuditTests(Base):
    @unittest.skipUnless(BUN, "需要 bun")
    def test_reclaim_then_audit_clean(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        reclaim = self.orch("reclaim", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(reclaim.returncode, 0, reclaim.stdout + reclaim.stderr)
        self.assertEqual(self.terminals(), {})
        audit = self.orch("audit", "--run-dir", str(self.run_dir), "--hc", str(FAKE_HC))
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        self.assertEqual(json.loads(audit.stdout)["verdict"], "CLEAN")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_audit_dirty_when_pane_alive(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        audit = self.orch("audit", "--run-dir", str(self.run_dir), "--hc", str(FAKE_HC))
        self.assertEqual(audit.returncode, orch.EXIT_FAIL)
        report = json.loads(audit.stdout)
        self.assertEqual(report["verdict"], "DIRTY")
        self.assertTrue(any("存活 pane" in problem for problem in report["problems"]))

    @unittest.skipUnless(BUN, "需要 bun")
    def test_audit_dirty_when_lock_held(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.orch("reclaim", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        with (self.run_dir / "orchestrator.lock").open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            audit = self.orch("audit", "--run-dir", str(self.run_dir), "--hc", str(FAKE_HC))
            fcntl.flock(fh, fcntl.LOCK_UN)
        self.assertEqual(audit.returncode, orch.EXIT_FAIL)
        self.assertIn("lock", json.dumps(json.loads(audit.stdout), ensure_ascii=False))

    @unittest.skipUnless(BUN, "需要 bun")
    def test_mutating_command_refuses_when_locked(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        with (self.run_dir / "orchestrator.lock").open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            proc = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "other", "--hc", str(FAKE_HC))
            fcntl.flock(fh, fcntl.LOCK_UN)
        self.assertEqual(proc.returncode, orch.EXIT_LOCKED)


class HardeningTests(Base):
    """本轮加固项的回归：证据升级、fail closed 的回收/收割/验收。"""

    @unittest.skipUnless(BUN, "需要 bun")
    def test_session_start_evidence_is_recorded(self):
        lane = self.write_spec()
        proc = self.dispatch(lane)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(self.state()["guard"]["session_start_seen"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_require_session_start_refuses_without_evidence(self):
        lane = self.write_spec()
        proc = self.dispatch(
            lane,
            env_extra={"FAKE_OMP_NO_SESSION_START": "1"},
            extra=["--require-session-start", "--session-start-timeout", "1"],
        )
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertEqual(self.sends(), [], "没有 session_start 证据不得投递 brief")
        self.assertEqual(self.terminals(), {}, "pane 必须被回收")
        self.assertIn("session-start", proc.stdout)

    @unittest.skipUnless(BUN, "需要 bun")
    def test_missing_session_start_warns_but_proceeds(self):
        lane = self.write_spec()
        proc = self.dispatch(lane, env_extra={"FAKE_OMP_NO_SESSION_START": "1"}, extra=["--session-start-timeout", "1"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.state()["guard"]["session_start_seen"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_send_unconfirmed_keeps_pane(self):
        lane = self.write_spec()
        proc = self.dispatch(lane, env_extra={"FAKE_HC_SEND_STARTED": "null"})
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["stage"], "send-unconfirmed")
        self.assertEqual(len(self.terminals()), 1, "送达未确认时保留 pane 供人工查看")
        self.assertEqual(self.state()["status"], "blocked")
        self.assertFalse(self.state()["brief_delivery_confirmed"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_previous_pane_alive_blocks_redispatch(self):
        lane = self.write_spec(attempt=1)
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.run_dir / "guard-receipt.json").unlink()
        before = len(self.terminals())
        lane2 = self.write_spec(
            attempt=2,
            previous={
                "final_status_line": "DONE: 上一轮",
                "failed_acceptance_output": "（无）",
                "head_sha": "0" * 40,
            },
        )
        proc = self.dispatch(lane2)
        self.assertEqual(proc.returncode, orch.EXIT_FAIL)
        self.assertIn("仍未回收", proc.stderr)
        self.assertEqual(len(self.terminals()), before, "上一轮 pane 存活时不得再开一个")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_reclaim_unknown_hc_error_is_dirty(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        proc = self.orch(
            "reclaim",
            "--run-dir",
            str(self.run_dir),
            "--owner",
            "test-owner",
            "--hc",
            str(FAKE_HC),
            env_extra={"FAKE_HC_GET_ERROR": "unavailable"},
        )
        self.assertEqual(proc.returncode, orch.EXIT_FAIL, proc.stdout + proc.stderr)
        self.assertIn("不可判定", proc.stdout)
        self.assertNotIn("reclaimed", json.loads(proc.stdout))

    @unittest.skipUnless(BUN, "需要 bun")
    def test_harvest_incomplete_read_fails_closed(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "screen-aol-t-run-lane-a-a1.txt").write_text(
            "DONE: 改完\nstarting_sha: abc\nchanged_files: src/a.txt\nchecks: true\n", encoding="utf-8"
        )
        harvest = self.orch(
            "harvest",
            "--run-dir",
            str(self.run_dir),
            "--owner",
            "test-owner",
            "--hc",
            str(FAKE_HC),
            env_extra={"FAKE_HC_READ_INCOMPLETE": "1"},
        )
        self.assertEqual(harvest.returncode, orch.EXIT_FAIL, harvest.stdout + harvest.stderr)
        delivery = json.loads(harvest.stdout)
        self.assertEqual(delivery["verdict"], "incomplete")
        self.assertEqual(delivery["parsed_verdict"], "done")
        self.assertFalse(delivery["read_complete"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_harvest_bash_off_requires_changed_files(self):
        lane = self.write_spec(bash=False)
        self.assertEqual(self.dispatch(lane).returncode, 0)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "screen-aol-t-run-lane-a-a1.txt").write_text(
            "DONE: 改完\nstarting_sha: abc\nchecks: true\n", encoding="utf-8"
        )
        harvest = self.orch("harvest", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(harvest.returncode, orch.EXIT_FAIL, harvest.stdout + harvest.stderr)
        self.assertEqual(json.loads(harvest.stdout)["verdict"], "unparsed")
        self.assertEqual(json.loads(harvest.stdout)["required_fields"], ["changed_files", "checks"])

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_refuses_branch_drift(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        git(self.lane, "checkout", "-q", "-b", "someone-else")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        self.assertEqual(json.loads(verify.stdout)["stage"], "branch")
        self.assertNotIn("verification", self.state())

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_refuses_rewritten_history(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        (self.lane / "README.md").write_text("amended\n", encoding="utf-8")
        git(self.lane, "add", "-A")
        git(self.lane, "commit", "-q", "--amend", "-m", "amended")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        self.assertEqual(json.loads(verify.stdout)["stage"], "history")
        self.assertNotIn("verification", self.state())

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_refuses_tampered_lane_json(self):
        lane = self.write_spec(acceptance=["true"])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        path = self.run_dir / "lane.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["acceptance"] = ["false"]
        path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        self.assertIn(json.loads(verify.stdout)["stage"], {"acceptance-drift", "lane-drift"})
        self.assertNotIn("verification", self.state())

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_refuses_deny_listed_acceptance_in_run_dir(self):
        lane = self.write_spec()
        self.assertEqual(self.dispatch(lane).returncode, 0)
        path = self.run_dir / "lane.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["acceptance"] = ["git push origin main"]
        path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        verify = self.orch("verify", "--run-dir", str(self.run_dir), "--owner", "test-owner", "--hc", str(FAKE_HC))
        self.assertEqual(verify.returncode, orch.EXIT_FAIL, verify.stdout + verify.stderr)
        self.assertEqual(json.loads(verify.stdout)["stage"], "spec")

    @unittest.skipUnless(BUN, "需要 bun")
    def test_verify_scrubs_env_by_default(self):
        lane = self.write_spec(acceptance=['test -z "$ALMA_OMP_TEST_SECRET"'])
        self.assertEqual(self.dispatch(lane).returncode, 0)
        verify = self.orch(
            "verify",
            "--run-dir",
            str(self.run_dir),
            "--owner",
            "test-owner",
            "--hc",
            str(FAKE_HC),
            env_extra={"ALMA_OMP_TEST_SECRET": "leaked"},
        )
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        self.assertEqual(json.loads(verify.stdout)["acceptance_env"], "scrubbed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
