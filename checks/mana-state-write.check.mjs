#!/usr/bin/env node
// canonical state 写入器 + run 初始化顺序契约自检（Issue #144）
// 无参数：断言 SKILL.md 的 canonical 写入器契约原文——写 state / 写 decisions.tsv 一律走
//         `mana-state.py`（append-decision / set-lane / set-run），禁临时脚本；lane 状态八值枚举；
//         state 记 orchestrator_tab_id/orchestrator_pane_id 与 lanes[].tab_id。
//         并断言「run 单 owner 执行入口」的**顺序契约**：① 建 tab → ② 暂存 id → ③ 起持锁 shell
//         → ④ 确认持锁 → ⑤ 持锁 shell 内初始化 state 并写入 id——任何「先写 state 再起持锁 shell」
//         的写法都是矛盾（state 写入必须在锁内），按行位置判定即失败。
//         工具能力：set-run --help 须含 --init（否则「锁内初始化 state」无法用 canonical 工具做）。
// --self-test：实跑 scripts/test_mana_state.py（真进程 drill：三个子命令 + 非法 status +
//         原子写/零 .tmp 残留 + --init 初始化），再跑四条负例：删关键原文必须失败、插回旧拓扑
//         `pane split --current --direction down` 必须失败、回退成「先写 state 再起持锁 shell」
//         的矛盾写法必须失败、删掉 --init 能力必须失败。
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
  {
    name: "run 初始化顺序契约（①–⑤）",
    snippets: [
      "① 建 tab → ② 暂存 id → ③ 起持锁 shell → ④ 确认持锁 → ⑤ 持锁 shell 内初始化 state 并写入 id",
      "先持锁后写 state 是硬序：state 写入必须在锁内",
    ],
  },
];

// state 写入的措辞标记（用于行内位置判定）
const WRITE_MARKERS = ["写进", "写入", "记进", "初始化 state", "初始化 `state.json`"];
const LOCK_MARKER = "起持锁 shell";

function assertContract(skill, help) {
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
  // 顺序矛盾检测：同一行里若同时出现「起持锁 shell」与 state 写入措辞，写入必须在起锁之后。
  // 旧写法「……把两者写进 state……，再在该 tab 的 root pane 里起持锁 shell」即由此判失败。
  for (const [index, line] of skill.split("\n").entries()) {
    if (!line.includes(LOCK_MARKER)) continue;
    const writeAt = Math.min(
      ...WRITE_MARKERS.map((marker) => {
        const at = line.indexOf(marker);
        return at < 0 ? Number.POSITIVE_INFINITY : at;
      }),
    );
    if (!Number.isFinite(writeAt)) continue;
    const lockAt = line.indexOf(LOCK_MARKER);
    assert.ok(
      lockAt < writeAt,
      `顺序矛盾：第 ${index + 1} 行先出现「起持锁 shell」再要求写 state 之前就已写 state——` +
        "state 写入必须在持锁 shell 内（先取锁，后写 state）：\n  " +
        line.trim().slice(0, 200),
    );
  }
  for (const command of ["append-decision", "set-lane", "set-run"]) {
    assert.ok(help.top.includes(command), `mana-state.py --help 须含子命令 ${command}`);
  }
  assert.ok(
    /(?:^|\s)--init(?:\s|$)/m.test(help.setRun),
    "mana-state.py set-run 须支持 --init（否则「持锁 shell 内初始化 state」无 canonical 入口）",
  );
}

function toolHelp() {
  // --init 属于 set-run 子命令，须查子命令的 help（顶层 --help 不列子命令专属选项）
  return {
    top: execFileSync("python3", [TOOL, "--help"], { encoding: "utf8" }),
    setRun: execFileSync("python3", [TOOL, "set-run", "--help"], { encoding: "utf8" }),
  };
}

function selfTest() {
  // 真进程 drill：scripts/test_mana_state.py 覆盖三子命令 + 非法 status + 原子性/零残留 + --init
  const run = spawnSync("python3", [TEST], { encoding: "utf8", timeout: 60_000 });
  const out = `${run.stdout ?? ""}${run.stderr ?? ""}`;
  console.log(out.trimEnd().split("\n").map((line) => `  ${line}`).join("\n"));
  assert.equal(run.status, 0, `test_mana_state.py 必须全绿，实际输出：\n${out}`);
  assert.ok(/(^|\n)OK(\n|$)/.test(out), `test_mana_state.py 必须报 OK，实际输出：\n${out}`);

  const skill = readFileSync(SKILL, "utf8");
  const help = toolHelp();
  assertContract(skill, help);
  console.log("  ✓ 正例：契约原文在位 + 顺序无矛盾 + 工具三子命令/--init 可自述 + drill 全绿");

  // 负例①：删关键原文 → 契约断言必须失败
  const broken = skill.split("**禁止临时 `/tmp` 脚本**").join("");
  assert.throws(
    () => assertContract(broken, help),
    (err) => err.message.includes("禁止临时"),
    "删「禁止临时 `/tmp` 脚本」后契约断言必须失败",
  );
  console.log("  ✗ 负例①：删「禁止临时 `/tmp` 脚本」→ 检查失败（负例证据）");

  // 负例②：插回旧拓扑命令 → 契约断言必须失败
  const splitBack = `${skill}\n- \`herdr pane split --current --direction down --cwd <p> --env MANA_WORKER=1 --no-focus\`\n`;
  assert.throws(
    () => assertContract(splitBack, help),
    (err) => err.message.includes("pane split --current --direction down"),
    "插回 `pane split --current --direction down` 后契约断言必须失败",
  );
  console.log("  ✗ 负例②：插回 `pane split --current --direction down` → 检查失败（负例证据）");

  // 负例③：回退成「先写 state 再起持锁 shell」的矛盾写法 → 顺序断言必须失败
  const contradiction = skill.replace(
    "  - ③ 在该 tab 的 root pane 里起持锁 shell",
    "  - ③ 先把两者写进 state，再在该 tab 的 root pane 里起持锁 shell",
  );
  assert.ok(contradiction !== skill, "负例③ 的替换目标未命中，drill 失效");
  assert.throws(
    () => assertContract(contradiction, help),
    (err) => err.message.includes("顺序矛盾"),
    "回退成「先写 state 再起持锁 shell」后顺序断言必须失败",
  );
  console.log("  ✗ 负例③：回退成「先写 state 再起持锁 shell」→ 检查失败（负例证据）");

  // 负例④：工具失去 --init（锁内初始化 state 无入口）→ 必须失败
  assert.throws(
    () => assertContract(skill, { ...help, setRun: help.setRun.replaceAll("--init", "--no-init") }),
    (err) => err.message.includes("--init"),
    "mana-state.py 失去 --init 后契约断言必须失败",
  );
  console.log("  ✗ 负例④：删掉工具 `--init` 能力 → 检查失败（负例证据）");

  assert.throws(
    () => assertContract(skill, { ...help, top: help.top.replaceAll("append-decision", "missing-command") }),
    (err) => err.message.includes("须含子命令 append-decision"),
    "顶层 help 缺少子命令必须失败",
  );
  console.log("  ✗ 负例⑤：顶层 help 缺少子命令 → 检查失败（负例证据）");

  console.log("✓ 合成 drill 通过：drill 全绿；删关键原文败；插回旧拓扑败；顺序矛盾败；无 --init 败");
}

if (process.argv.includes("--self-test")) {
  selfTest();
} else {
  assertContract(readFileSync(SKILL, "utf8"), toolHelp());
  console.log(
    "✓ SKILL.md canonical state 写入器契约断言通过（三子命令/禁临时脚本/八值枚举/tab 入 state/初始化顺序无矛盾）",
  );
}
