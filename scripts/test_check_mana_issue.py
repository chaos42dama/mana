"""check-mana-issue.py 的真实进程回归测试（subprocess 调脚本断言退出码与文案）。"""

import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("check-mana-issue.py")

FULL_BODY = "\n".join(
    [
        "# 某目标",
        "## Depends on",
        "- 父 Issue：#12",
        "- 前置：无。",
        "## Files（边界）",
        "- `scripts/x.py`（新建）",
        "### Build",
        "- 标准库实现。",
        "**Verify（unit、live）**",
        "- unit（lane 自证）",
        "  命令：`node checks/mana-install.check.mjs --self-test`",
        "  期望：exit 0（自证通过）",
        "- live（合成 drill）",
        "  命令：`bash scripts/mana-selftest.sh`",
        "  期望：exit 0（全回归绿）",
        "## Review gate",
        "- 「实际：<输出摘要>」，绑定 head_sha。",
        "## Merge",
        "- squash merge 后清理。",
    ]
)


def run(body: str, extra_args: list[str] | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPT), "--body", "-"]
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(
        cmd,
        input=body, capture_output=True, text=True, timeout=10, check=False,
    )


class CheckManaIssueTest(unittest.TestCase):
    def test_full_skeleton_passes(self):
        result = run(FULL_BODY)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("6 段齐备", result.stdout)

    def test_each_missing_section_fails_and_names_it(self):
        lines = FULL_BODY.splitlines()
        for name in ("Depends on", "Files", "Build", "Verify", "Review gate", "Merge"):
            with self.subTest(section=name):
                start = next(i for i, ln in enumerate(lines) if ln.lstrip("#* ").startswith(name))
                end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith(("#", "**"))), len(lines))
                broken = "\n".join(lines[:start] + lines[end:])
                result = run(broken)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stdout + result.stderr)

    def test_verify_without_unit_or_live_fails(self):
        for sub in ("unit", "live"):
            with self.subTest(sub=sub):
                result = run(FULL_BODY.replace(f"- {sub}", "- 其它"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"缺 `{sub}` 子项", result.stdout + result.stderr)

    def test_verify_sub_items_require_command_and_expected(self):
        for marker, sub, label in (
            ("命令：`node checks/mana-install.check.mjs --self-test`", "unit", "命令"),
            ("期望：exit 0（全回归绿）", "live", "期望"),
        ):
            with self.subTest(sub=sub, label=label):
                result = run(FULL_BODY.replace(marker, ""))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"`{sub}` 子项缺", result.stdout)
                self.assertIn(label, result.stdout)

    def test_numbered_headings_and_nested_unit_live_pass(self):
        body = (
            FULL_BODY.replace("**Verify（unit、live）**", "## 4. Verify")
            .replace("- unit（lane 自证）", "### 4.1 Unit")
            .replace("- live（合成 drill）", "### 4.2 Live")
            .replace("## Review gate", "## 5. Review gate")
            .replace("## Merge", "## 6. Merge")
        )
        result = run(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dangerous_command_is_rejected(self):
        for cmd in ("rm -rf /", "git push --force origin main", "sudo bash scripts/mana-selftest.sh"):
            with self.subTest(cmd=cmd):
                result = run(FULL_BODY.replace("bash scripts/mana-selftest.sh", cmd))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("危险操作", result.stdout)

    def test_build_declaration_does_not_exempt_missing_target(self):
        body = FULL_BODY.replace(
            "- `scripts/x.py`（新建）",
            "- `scripts/x.py`（新建）",
        )
        # 把新路径声明放到 Build 段而不是 Files 段
        body = body.replace("### Build\n- 标准库实现。", "### Build\n- 标准库实现。\n- 新增 `tests/test_new.sh` 与 `--new-flag`")
        body = body.replace("bash scripts/mana-selftest.sh", "bash tests/test_new.sh --new-flag")
        result = run(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("未在 Files 段声明", result.stdout)

    def test_declared_new_command_targets_pass(self):
        body = (
            FULL_BODY.replace(
                "- `scripts/x.py`（新建）",
                "- `scripts/x.py`（新建）\n- `tests/test_new.sh`（新增）\n- 新增 `--new-flag` 参数",
            ).replace("bash scripts/mana-selftest.sh", "bash tests/test_new.sh --new-flag")
        )
        result = run(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_command_must_be_executable(self):
        with self.subTest(missing="path"):
            result = run(FULL_BODY.replace("checks/mana-install.check.mjs", "checks/nope.check.mjs"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("路径不存在", result.stdout)
        with self.subTest(missing="flag"):
            result = run(FULL_BODY.replace("bash scripts/mana-selftest.sh", "bash scripts/mana-selftest.sh --bogus-flag"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("不受支持", result.stdout)

    def test_chinese_sub_item_labels_are_equivalent(self):
        body = (
            FULL_BODY.replace("- unit（lane 自证）", "- 单元（lane 自证）")
            .replace("- live（合成 drill）", "- 实盘（合成 drill）")
        )
        result = run(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        missing = run(body.replace("- 单元（lane 自证）", "- 其它"))
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("unit", missing.stdout)

    def test_review_gate_requires_actual_and_sha(self):
        with self.subTest(missing="实际"):
            result = run(FULL_BODY.replace("- 「实际：<输出摘要>」，绑定 head_sha。", "- PR 描述贴输出。"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("实际", result.stdout)
        with self.subTest(missing="SHA"):
            result = run(FULL_BODY.replace("绑定 head_sha", "贴输出"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SHA", result.stdout)

    def test_cli_errors(self):
        result = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--body", result.stderr)

    def test_empty_body_lists_all_missing(self):
        result = run("")
        self.assertEqual(result.returncode, 1)
        out = result.stdout + result.stderr
        for name in ("Depends on", "Files", "Build", "Verify", "Review gate", "Merge"):
            self.assertIn(name, out)

    def test_multi_lane_requires_shared_contracts_and_ownership(self):
        multi_body = FULL_BODY + "\n- lane-a 与 lane-b 并行执行\n"
        res_missing = run(multi_body)
        self.assertNotEqual(res_missing.returncode, 0)
        self.assertIn("Shared contracts", res_missing.stdout)
        self.assertIn("Ownership", res_missing.stdout)

        multi_ok = (
            multi_body
            + "## Shared contracts\n- 无跨 lane 可变接口\n"
            + "## Ownership\n- lane-a: scripts/a.py\n- lane-b: scripts/b.py\n"
        )
        res_ok = run(multi_ok)
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

        multi_conflict = (
            multi_body
            + "## Shared contracts\n- 无\n"
            + "## Ownership\n- lane-a: scripts/a.py\n- lane-b: scripts/a.py\n"
        )
        res_conflict = run(multi_conflict)
        self.assertNotEqual(res_conflict.returncode, 0)
        self.assertIn("双写冲突", res_conflict.stdout)


if __name__ == "__main__":
    unittest.main()
