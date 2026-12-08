#!/usr/bin/env node
// canonical state 写入器契约自检（Issue #144）
// 无参数：断言 SKILL.md 的 canonical 写入器契约原文——写 state / 写 decisions.tsv 一律走
//         `mana-state.py`（append-decision / set-lane / set-run），禁临时脚本；lane 状态八值枚举；
//         state 记 orchestrator_tab_id/orchestrator_pane_id 与 lanes[].tab_id。
//         并断言工具在位（--help 可自述用法）。
// --self-test：实跑 scripts/test_mana_state.py（真进程 drill：三个子命令 + 非法 status +
//         原子写/零 .tmp 残留），再跑两条负例：删关键断言原文必须失败、插回旧拓扑
//         `pane split --current --direction down` 必须失败。
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { execFileSync, spawnSync } from "node:child_process";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = fileURLToPath(new URL("..", import.meta.url));
const SKILL = join(REPO, "skills/mana/SKILL.md");
const TOOL = join(REPO, "scripts/mana-state.py");
const TEST = join(REPO, "scripts/test_mana_state.py");

const REQUIRED = [
  {
    name: "canonical 写入器入口",
    snippets: [
      "scripts/mana-state.py",
      "`append-decision` / `set-lane` / `set-run`",
      "**禁止临时 `/tmp` 脚本**",
    ],
  },
  {
    name: "lane 状态八值枚举",
    snippets: ["`planned|running|verifying|verified|reclaimed|landed|blocked|failed`"],
  },
  {
    name: "tab 拓扑入 state",
    snippets: ["orchestrator_tab_id, orchestrator_pane_id", "tab_id, pane_id, agent_name"],
  },
];

function assertContract(skill) {
  for (const group of REQUIRED) {
    for (const snippet of group.snippets) {
      assert.ok(
        skill.includes(snippet),
        `缺关键原文【${group.name}】：\n  「${snippet}」\n  请核对 ${SKILL} 该句是否被删改（按内容匹配，不按行号）`,
      );
    }
  }
  assert.ok(
    !skill.includes("pane split --current --direction down"),
    "SKILL.md 不得残留旧拓扑命令 `pane split --current --direction down`（Issue #144 起 lane 走 tab）",
  );
  const help = execFileSync("python3", [TOOL, "--help"], { encoding: "utf8" });
  for (const command of ["append-decision", "set-lane", "set-run"]) {
    assert.ok(help.includes(command), `mana-state.py --help 须含子命令 ${command}`);
  }
}

function selfTest() {
  // 真进程 drill：scripts/test_mana_state.py 覆盖三子命令 + 非法 status + 原子性/零残留
  const run = spawnSync("python3", [TEST], { encoding: "utf8", timeout: 60_000 });
  const out = `${run.stdout ?? ""}${run.stderr ?? ""}`;
  console.log(out.trimEnd().split("\n").map((line) => `  ${line}`).join("\n"));
  assert.equal(run.status, 0, `test_mana_state.py 必须全绿，实际输出：\n${out}`);
  assert.ok(/(^|\n)OK(\n|$)/.test(out), `test_mana_state.py 必须报 OK，实际输出：\n${out}`);

  const skill = readFileSync(SKILL, "utf8");
  assertContract(skill);
  console.log("  ✓ 正例：契约原文在位 + 工具三子命令可自述 + drill 全绿");

  // 负例①：删关键原文 → 契约断言必须失败
  const broken = skill.split("**禁止临时 `/tmp` 脚本**").join("");
  assert.throws(
    () => assertContract(broken),
    (err) => err.message.includes("禁止临时"),
    "删「禁止临时 `/tmp` 脚本」后契约断言必须失败",
  );
  console.log("  ✗ 负例①：删「禁止临时 `/tmp` 脚本」→ 检查失败（负例证据）");

  // 负例②：插回旧拓扑命令 → 契约断言必须失败
  const splitBack = `${skill}\n- \`herdr pane split --current --direction down --cwd <p> --env MANA_WORKER=1 --no-focus\`\n`;
  assert.throws(
    () => assertContract(splitBack),
    (err) => err.message.includes("pane split --current --direction down"),
    "插回 `pane split --current --direction down` 后契约断言必须失败",
  );
  console.log("  ✗ 负例②：插回 `pane split --current --direction down` → 检查失败（负例证据）");

  console.log("✓ 合成 drill 通过：drill 全绿；删关键原文败；插回旧拓扑败");
}

if (process.argv.includes("--self-test")) {
  selfTest();
} else {
  assertContract(readFileSync(SKILL, "utf8"));
  console.log("✓ SKILL.md canonical state 写入器契约断言通过（三子命令/禁临时脚本/八值枚举/tab 入 state）");
}
