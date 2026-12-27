#!/usr/bin/env python3
"""Alma 调度 omp worker 的最小编排原型（以 mana 的机制为基础，改走 hc 控制面）。

与 mana 的对应关系（详见同目录 README.md）：
  mana 的 run 单 owner 锁      -> 本脚本每个 mutating 命令持 `<run_dir>/orchestrator.lock`（flock，冲突退出 73）
  mana 的 state.json + 决策轨迹 -> `<run_dir>/state.json` + `<run_dir>/decisions.jsonl`（原子写）
  mana 的 MANA_WORKER 三件套    -> `worker/alma-omp-guard.ts`（omp 受信扩展，默认拒绝 + receipt）
  mana 的 brief 三段式 / 合并 brief -> `build_brief()`（原样搬入，禁止摘要）
  mana 的 `DONE:`/`BLOCKED:` 契约 -> `parse_delivery()`（自然语言「完成」不采信）
  mana 的「DONE 是 claim 不是 verdict」-> `cmd_verify()` 由编排者复跑 acceptance 并绑 head_sha
  mana 的 landing 只由 orchestrator 做 -> 本原型**完全不含** push / merge / PR 代码路径

fail closed 原则：任何无法证明的保护（守卫未确认加载、flag 未在 `omp --help` 中出现、
工作树不是独立 worktree、receipt 校验不过）都拒绝派发或立即回收 pane，绝不降级放行。

本脚本只做编排；不含任何模型调用。真实 omp 端到端未验证，见 README「验证状态」。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "alma-omp-lane/1"
GUARD_SCHEMA = "alma-omp-guard/1"
EXIT_LOCKED = 73
EXIT_FAIL = 2

PROTECTED_BRANCHES = {"main", "master", "develop", "trunk", "release", "HEAD"}
PROTECTED_PATH_TOKENS = (".env", ".ssh/", "id_rsa", ".git/", ".omp/", ".alma/", "node_modules/")
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
NAME_RE = re.compile(r"[^a-z0-9_-]+")

# 只允许这些额外 omp flag；其余（含 --auto-approve/--yolo/--extension/--add-dir/--skills/--print/--mode）一律拒绝。
ALLOWED_EXTRA_OMP_FLAGS = {"--model", "--provider", "--thinking", "--system-prompt", "--append-system-prompt"}
FORBIDDEN_OMP_FLAGS = {
    "--auto-approve",
    "--yolo",
    "--approval-mode",
    "--extension",
    "-e",
    "--hook",
    "--trusted-extension",  # 由本脚本自己生成，不接受外部覆盖
    "--plugin-dir",
    "--add-dir",
    "--skills",
    "--skill",
    "--no-skills",
    "--no-rules",
    "--print",
    "--mode",
    "--resume",
    "--continue",
    "--fork",
    "--no-session",
    "--session-dir",
    "--max-time",
}

# acceptance / 静态门：命令里出现即拒绝（编排者复跑的命令不得带发布/破坏语义）。
ACCEPTANCE_DENY = (
    (r"\bgit\s+push\b", "git push"),
    (r"\bgit\s+reset\s+--hard\b", "git reset --hard"),
    (r"\bpr\s+(create|merge)\b", "pr create/merge"),
    (r"--force-push", "--force-push"),
    (r"\brm\s+-[a-zA-Z]*[rf]", "rm -r/-f"),
    (r"\b(gh|fj|glab)\b", "forge CLI"),
    (r"(^|[\s;&|(])alma(\s|$)", "alma CLI"),
    (r"(^|[\s;&|(])(hc|herdr)(\s|$)", "pane 控制面"),
    (r"(^|[\s;&|(])(curl|wget|ssh|scp)(\s|$)", "网络/外部通道"),
)

# lane spec 里的 space → Alma 的 herdr.space 标签值。
# Alma 会把标签值再拼一次自己的前缀（hc:），所以编排器只允许传**裸 id**（sp<hex>）；
# 带 'hc:' 前缀的写法在归一化后等价，形态不合法的值一律判 spec 非法（fail closed）。
SPACE_PREFIX_RE = re.compile(r"^hc:", re.IGNORECASE)
SPACE_ID_RE = re.compile(r"^sp[0-9a-f]+$")

STATUS_RE = re.compile(r"^(DONE|BLOCKED):\s*(.*)$")
# 字段标签：字段名 + 可选的括号补充说明 + 冒号（半角/全角都认）+ 行内值。
# 真实模型常写 "checks（bash 已禁用，交编排者复跑）:" 这种带括号说明的标签。
FIELD_LABEL_RE = re.compile(r"^(?P<label>[A-Za-z_][A-Za-z0-9_]*)\s*(?:[（(][^）)]*[）)])?\s*[:：]\s*(?P<value>.*)$")
# 列表项作为字段值："- xxx" / "1. xxx" / "* xxx" / "• xxx"
LIST_ITEM_RE = re.compile(r"^(?:[-*•·–—]|\d+[.)])\s+(?P<text>.*)$")
# TUI 边框/状态栏等界面残留：不能当成字段值（否则会被并进最后一个字段）。
CHROME_RE = re.compile(r"[─│┃┆┊╎╭╰├┤┌┐└┘╞╡╪╫┬┴┬┴]|-{4,}|^\+-{2,}")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
EDGE_RE = re.compile(r"^[\s│┃┆┊|╎]+|[\s│┃┆┊|╎]+$")

# omp TUI 的**提示句 / 状态栏残行**（第二轮真实 harvest 暴露）：
# `Read brief.txt and execute instructions` 这类提示行会被并进最后一个字段的值，
# 看起来像工人交付内容，其实只是界面残留。整行匹配才剔除，避免误删工人正文。
OMP_RESIDUE_RULES: tuple[tuple[str, re.Pattern], ...] = (
    # omp 提示句：Read <file> and execute instructions
    (
        "omp-hint-read-execute",
        re.compile(r"^read\s+\S+\s+and\s+execute\s+instructions$", re.IGNORECASE),
    ),
    # omp 提示句：按键提示（press <key> to ... / ctrl+c to ... / esc to ... / ? for shortcuts）
    (
        "omp-hint-keypress",
        re.compile(
            r"^(?:press\s+\S+\s+to\s+\S+|ctrl\+[a-z]\s+to\s+\S+|esc(ape)?\s+to\s+\S+|\?\s+for\s+shortcuts)$",
            re.IGNORECASE,
        ),
    ),
    # 纯状态栏残行：耗时 / token 计数（8.8s · 1.1K tok this turn、200K tokens left）
    (
        "omp-status-turn",
        re.compile(r"^\d+(?:\.\d+)?\s*(?:ms|s)\b.*\btok\b", re.IGNORECASE),
    ),
    (
        "omp-status-bar",
        re.compile(r"^\d+(?:\.\d+)?\s*[KMG]\b.*\b(?:tok(?:ens?)?|ctx|context|left|used|free)\b", re.IGNORECASE),
    ),
)
# 同一个提示句可能跟在字段值后面（同一行或续行），所以还要能从值里剥掉。
OMP_HINT_INLINE_RE = re.compile(r"read\s+\S+\s+and\s+execute\s+instructions", re.IGNORECASE)


class Fail(Exception):
    """fail closed：任何不确定都变成拒绝。"""


class Locked(Exception):
    pass


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def spec_sha256(spec: dict) -> str:
    """lane 规格的规范化哈希：verify 用它发现 run_dir/lane.json 被改写。"""
    blob = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# verify 复跑 acceptance 时只保留这些环境变量：acceptance 跑的是**工人写的代码**，
# 不该让它继承编排者进程里的令牌（API key、ALMA_*、GIT_* 等）。注意 /bin/bash -lc 是登录 shell，
# 用户的 profile 仍可能把变量加回来；要彻底隔离需 sandbox-exec / 容器（未完成项）。
VERIFY_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "SHELL", "USER", "LOGNAME", "CI", "TZ")


def verify_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in VERIFY_ENV_KEYS if key in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env["ALMA_OMP_VERIFY"] = "1"
    return env


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Fail(f"无法读取 JSON {path}: {exc}") from exc


@contextlib.contextmanager
def run_lock(run_dir: Path, owner: str):
    """单 owner：整个 mutating 命令期间持锁；冲突退出 73（不删锁文件，避免 inode 分裂）。"""
    if not owner or not owner.strip() or not owner.isprintable():
        raise Fail("必须提供可读的 --owner 会话标识")
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "orchestrator.lock").open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Locked(f"run 已被占用：{run_dir}") from exc
        fh.seek(0)
        fh.truncate()
        json.dump({"owner": owner, "pid": os.getpid(), "run_dir": str(run_dir)}, fh)
        fh.write("\n")
        fh.flush()
        yield


def append_decision(run_dir: Path, phase: str, decision: str, reason: str, evidence: str, result: str) -> None:
    record = {
        "time": now_iso(),
        "phase": phase,
        "decision": decision,
        "reason": reason,
        "evidence": evidence[:4000],
        "result": result,
    }
    with (run_dir / "decisions.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- spec


def load_spec(path: Path) -> dict:
    spec = load_json(path)
    if not isinstance(spec, dict):
        raise Fail("lane spec 必须是 JSON object")
    return spec


def normalize_space(value) -> tuple[str | None, list[str]]:
    """把 lane spec 里的 space 归一化成 Alma 的**裸**工作区 id。

    实测（真实派发）：spec 里写带前缀的显示形式 "hc:sp<hex>"，编排器原样拼成
    `--label herdr.space=hc:sp<hex>`，Alma 会再拼一次自己的前缀，于是另开一个工作区
    `hc:hc:sp<hex>`，本该加入的工作区仍是 0 chats。

    规则：
      1. 去掉前导 `hc:`（大小写不敏感，只去一层）；
      2. 归一化结果必须是裸 id 形态 `sp<hex>`（小写十六进制），否则判 spec 非法（fail closed）；
      3. 归一化后的值就是要拼进标签的裸 id，与 `alma herdr workspaces` 输出里的裸 id 一致。
    """
    if not isinstance(value, str):
        return None, ["space 必须是字符串"]
    raw = value.strip()
    if not raw:
        return None, ["space 不得为空字符串"]
    bare = SPACE_PREFIX_RE.sub("", raw, count=1)
    if not SPACE_ID_RE.match(bare):
        return None, [
            f"space 形态非法（期望裸 id sp<hex>，或带 hc: 前缀的同一 id）：{value!r}"
        ]
    return bare, []


def space_audit(spec: dict) -> dict | None:
    """归一化前后的 space 值（记进 state / plan 输出，便于审计）。"""
    if "space" not in spec:
        return None
    raw = spec.get("space")
    bare, problems = normalize_space(raw)
    return {"raw": raw, "normalized": bare, "problems": problems}


def validate_spec(spec: dict) -> list[str]:
    """返回问题列表；空列表才算合法。"""
    problems: list[str] = []

    def need(key: str):
        if key not in spec:
            problems.append(f"缺少字段 {key}")
            return None
        return spec[key]

    for key in ("run_id", "lane_id"):
        value = need(key)
        if not isinstance(value, str) or not ID_RE.match(value):
            problems.append(f"{key} 必须匹配 {ID_RE.pattern}")

    attempt = spec.get("attempt", 1)
    if not isinstance(attempt, int) or attempt < 1:
        problems.append("attempt 必须是 >=1 的整数")

    for key in ("goal", "context"):
        value = need(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{key} 必须是非空字符串")

    instructions = need("instructions")
    if not isinstance(instructions, list) or not instructions or not all(
        isinstance(i, str) and i.strip() for i in instructions
    ):
        problems.append("instructions 必须是非空字符串列表")

    allow = need("allow_paths")
    if not isinstance(allow, list) or not allow:
        problems.append("allow_paths 必须非空（否则工人无法写入，fail closed）")
    else:
        for pattern in allow:
            if not isinstance(pattern, str) or not pattern.strip():
                problems.append("allow_paths 含空项")
                continue
            if pattern.startswith("/") or pattern.startswith("~"):
                problems.append(f"allow_paths 必须是相对路径：{pattern}")
            if ".." in pattern.split("/"):
                problems.append(f"allow_paths 不得含 ..：{pattern}")
            if any(token in pattern for token in PROTECTED_PATH_TOKENS):
                problems.append(f"allow_paths 触及受保护片段：{pattern}")

    acceptance = need("acceptance")
    if not isinstance(acceptance, list) or not acceptance:
        problems.append("acceptance 必须非空（编排者要原样复跑）")
    else:
        for cmd in acceptance:
            if not isinstance(cmd, str) or not cmd.strip():
                problems.append("acceptance 含空项")
                continue
            for pattern, label in ACCEPTANCE_DENY:
                if re.search(pattern, cmd):
                    problems.append(f"acceptance 命令含禁止语义（{label}）：{cmd}")

    worktree = need("worktree")
    if not isinstance(worktree, str) or not worktree.startswith("/"):
        problems.append("worktree 必须是绝对路径")

    branch = need("branch")
    if not isinstance(branch, str) or not branch.strip():
        problems.append("branch 必须是非空字符串")
    elif branch in PROTECTED_BRANCHES or branch.startswith("release/"):
        problems.append(f"branch 不得是受保护分支：{branch}")

    max_wall = spec.get("max_wall_minutes", 30)
    if not isinstance(max_wall, int) or max_wall <= 0:
        problems.append("max_wall_minutes 必须是正整数")

    if spec.get("brief_delivery", "file") not in {"file", "paste"}:
        problems.append("brief_delivery 只能是 file 或 paste")

    if "space" in spec:
        _, space_problems = normalize_space(spec.get("space"))
        problems.extend(space_problems)

    extra = spec.get("omp", {}).get("extra_flags", []) if isinstance(spec.get("omp"), dict) else []
    if not isinstance(extra, list):
        problems.append("omp.extra_flags 必须是列表")
    else:
        for item in extra:
            if not isinstance(item, str) or not item.startswith("--"):
                problems.append(f"omp.extra_flags 项必须以 -- 开头：{item!r}")
                continue
            flag = item.split("=", 1)[0]
            if flag in FORBIDDEN_OMP_FLAGS:
                problems.append(f"omp.extra_flags 含禁止 flag：{flag}")
            elif flag not in ALLOWED_EXTRA_OMP_FLAGS:
                problems.append(f"omp.extra_flags 不在允许清单 {sorted(ALLOWED_EXTRA_OMP_FLAGS)}：{flag}")

    if attempt >= 2:
        previous = spec.get("previous")
        required = ("final_status_line", "failed_acceptance_output")
        if not isinstance(previous, dict):
            problems.append("attempt>=2 必须带 previous（合并 brief 材料），禁止摘要式重投")
        else:
            for key in required:
                value = previous.get(key)
                if not isinstance(value, str) or not value.strip():
                    problems.append(f"previous.{key} 缺失（合并 brief 必须逐字带上）")
            if not (previous.get("head_sha") or previous.get("dirty_status")):
                problems.append("previous 必须给 head_sha 或 dirty_status 之一")

    return problems


# --------------------------------------------------------------------------- brief


def build_brief(spec: dict) -> str:
    """三段式 brief（goal/context/instructions）+ 契约；attempt>=2 时按 mana 模板合并。"""
    attempt = spec.get("attempt", 1)
    allow = ", ".join(spec["allow_paths"])
    gates = spec.get("gates") or ["本 lane 的唯一门禁是 acceptance 段列出的命令"]
    stops = spec.get("stop_conditions") or [
        "acceptance 全部通过且工作区洁净",
        "或以 BLOCKED: 上报（附 QUESTION:/RECOMMENDED:）",
    ]
    bash = "已开启（仍受拒绝表约束，命令触及远端/网络/控制面即被拦）" if spec.get("bash") else "已禁用（需要执行命令时写进 checks 段交编排者复跑）"
    if spec.get("bash"):
        fields_line = [
            "- 必填字段：`starting_sha`、`checks`（缺任一、或该字段值为空 → 判为 unparsed，不会被采信）。",
            "- 其余可选字段：`commit_shas`、`changed_files`、`blockers`。",
        ]
        tree_line = "- `DONE:` 之前工作区必须洁净（`git status --short` 为空）；提交只做本地 commit。"
    else:
        fields_line = [
            "- 必填字段：`changed_files`、`checks`（缺任一、或该字段值为空 → 判为 unparsed，不会被采信）。",
            "- 其余可选字段：`blockers`。",
        ]
        tree_line = (
            "- bash 已禁用：你无法提交、也取不到 starting_sha；把改动留在工作区并全部列入 changed_files。"
            "编排者的 verify 会因工作树脏而拒绝绑定 head_sha，所以本 lane 的 DONE 只是待复核的 claim。"
        )
    lines = [
        f"【ALMA-OMP lane brief】run={spec['run_id']} lane={spec['lane_id']} attempt={attempt}",
        f"Issue: {spec.get('issue', 'n/a')}",
        "",
        "## goal",
        spec["goal"],
        "",
        "## context",
        spec["context"],
        "",
        "## instructions",
    ]
    lines += [f"- {item}" for item in spec["instructions"]]
    lines += [
        "",
        "## 真门禁清单",
    ]
    lines += [f"- {item}" for item in gates]
    lines += [
        "- 宿主工具/面板对非本语言文件的诊断不构成门禁，不要据此改代码；若确认为误报，记进『决策』段。",
        "",
        "## acceptance（编排者会原样复跑，以其退出码为准）",
    ]
    lines += [f"{i}. `{cmd}`" for i, cmd in enumerate(spec["acceptance"], start=1)]
    lines += [
        "",
        "## 文件边界",
        f"- 只允许修改：{allow}",
        "- 不得触碰 .git/ .env .ssh/ node_modules/ 等受保护路径；不得写出工作区。",
        "",
        "## 禁止事项",
        "- 不得 push / merge / 开 PR / 发任何外部消息；landing 只由编排者做。",
        "- 不得调用 alma / hc / herdr / gh / fj 等 CLI，不得启动嵌套编码 agent。",
        "- 不得提问（守卫已拦 ask）；需要决策时自决并写进『决策』段。",
        f"- bash：{bash}",
        "",
        "## 交付契约",
        "- 最终一条消息必须以 `DONE:` 或 `BLOCKED:` 开头（首字符）。",
        "- 字段格式：**一行一字段**，写作 `字段名: 值` —— 字段名与值必须同一行，值不要挪到下一行。",
        *fields_line,
        "- 字段名只允许小写字母/数字/下划线；标签后可带括号补充说明，但括号后必须紧跟冒号（如 `checks（交编排者复跑）:`）。",
        "- 严格格式示例（下面每行的 `>` 只是示例标记，不要抄；解析器只认「字段名: 值」同行）：",
        "  > DONE: 已按契约交付",
        "  > changed_files: docs/NOTE.md",
        "  > checks: python3 -c \"...\" → 退出码 0（已用 read 工具核验）",
        "  > blockers: 无",
        "- 多个文件/多条命令写成一行内联（如 `changed_files: a.py, b.py`）；确实要多行时，也不要把字段值留空。",
        "- `BLOCKED:` 后必须紧跟 `QUESTION:` 与 `RECOMMENDED:` 两行。",
        tree_line,
        "- 不要用自然语言「完成」代替状态行。",
        "",
        "## 停止条件",
    ]
    lines += [f"- {item}" for item in stops]

    if attempt >= 2:
        previous = spec["previous"]
        lines += [
            "",
            f"## 合并 brief 材料（第 {attempt} 轮；以下均为上一轮原文，禁止摘要）",
            "### 前一轮最终状态行（逐字）",
            previous["final_status_line"],
            "### 前一轮现场",
            f"- head SHA：{previous.get('head_sha') or '（未提交）'}",
            f"- 工作树：{previous.get('dirty_status') or '（洁净）'}",
            "### 前一轮验收失败实际输出（编排者复跑原文）",
            previous["failed_acceptance_output"],
            "### 历次后续指令",
        ]
        follow = previous.get("follow_up_instructions") or ["（无）"]
        lines += [f"- {item}" for item in follow]
        lines += ["### 已作出的自决结论"]
        decisions = previous.get("decisions") or ["（无）"]
        lines += [f"- {item}" for item in decisions]
    return "\n".join(lines) + "\n"


def send_text(spec: dict, brief_path: Path, brief: str) -> str:
    if spec.get("brief_delivery", "file") == "paste":
        return brief
    return (
        f"[ALMA-OMP-LANE] run={spec['run_id']} lane={spec['lane_id']} attempt={spec.get('attempt', 1)}\n"
        f"用 read 工具读取 {brief_path} 并严格按其执行。\n"
        "最终消息必须以 DONE: 或 BLOCKED: 开头。\n"
    )


# --------------------------------------------------------------------------- argv


def terminal_name(spec: dict) -> str:
    raw = f"aol-{spec['run_id']}-{spec['lane_id']}-a{spec.get('attempt', 1)}".lower()
    return NAME_RE.sub("-", raw).strip("-")[:32]


def build_omp_flags(spec: dict, run_dir: Path, guard_path: Path) -> list[str]:
    """带值 flag 一律用 `--flag=value` 形式（与本机 `omp --help` 的文档写法一致；空格形式是否被接受未实测）。"""
    flags = [
        f"--trusted-extension={guard_path}",
        f"--session-dir={run_dir / 'session'}",
        f"--max-time={int(spec.get('max_wall_minutes', 30)) * 60}",
    ]
    if not spec.get("skills", False):
        flags.append("--no-skills")
    if not spec.get("rules", False):
        flags.append("--no-rules")
    if not spec.get("context_files", False):
        # 仓库里的 AGENTS.md / CLAUDE.md 会被自动注入工人上下文；默认关掉，brief 是唯一指令源。
        flags.append("--no-context-files")
    extra = spec.get("omp", {}).get("extra_flags", []) if isinstance(spec.get("omp"), dict) else []
    for item in extra:
        head = str(item).split("=", 1)[0]
        if head in FORBIDDEN_OMP_FLAGS or head not in ALLOWED_EXTRA_OMP_FLAGS:
            raise Fail(f"拒绝生成未授权 omp flag：{item}")
    flags += [str(item) for item in extra]
    for flag in flags:
        head = flag.split("=", 1)[0]
        if head in {"--auto-approve", "--yolo"}:
            raise Fail(f"拒绝生成 blanket 批准 flag：{flag}")
    return flags


def build_env(spec: dict, run_dir: Path, guard_path: Path) -> dict[str, str]:
    return {
        "ALMA_OMP_WORKER": "1",
        "ALMA_OMP_RUN_ID": spec["run_id"],
        "ALMA_OMP_LANE_ID": spec["lane_id"],
        "ALMA_OMP_ATTEMPT": str(spec.get("attempt", 1)),
        "ALMA_OMP_LANE_ALLOW_PATHS": ",".join(spec["allow_paths"]),
        "ALMA_OMP_ALLOW_BASH": "1" if spec.get("bash") else "0",
        "ALMA_OMP_GUARD_RECEIPT": str(run_dir / "guard-receipt.json"),
        "ALMA_OMP_GUARD_PATH": str(guard_path),
        "ALMA_OMP_RUN_DIR": str(run_dir),
        "ALMA_OMP_EXTRA_READ_PATHS": str(run_dir),
        "ALMA_OMP_LANE_EVENTS_PATH": str(run_dir / "lane.events.jsonl"),
    }


def build_hc_argv(spec: dict, run_dir: Path, guard_path: Path, hc_bin: str = "hc") -> list[str]:
    argv = [
        hc_bin,
        "run",
        "--json",
        "--bg",
        "--no-parent",
        "--outlive-parent",
        "--no-notify",
        "--name",
        terminal_name(spec),
        "--cwd",
        spec["worktree"],
        "--label",
        f"run={spec['run_id']}",
        "--label",
        f"lane={spec['lane_id']}",
        "--label",
        f"attempt={spec.get('attempt', 1)}",
        "--label",
        "alma.omp.guard=1",
    ]
    if "space" in spec:
        bare, space_problems = normalize_space(spec.get("space"))
        if space_problems:
            raise Fail("space 非法：" + "; ".join(space_problems))
        # 只拼裸 id：Alma 会把标签值再拼一次自己的前缀，带前缀会另开工作区。
        argv += ["--label", f"herdr.space={bare}"]
    argv.append("--")
    argv.append("env")
    argv += [f"{k}={v}" for k, v in build_env(spec, run_dir, guard_path).items()]
    argv.append("omp")
    argv += build_omp_flags(spec, run_dir, guard_path)
    return argv


# --------------------------------------------------------------------------- hc / tools


def run_proc(argv: list[str], timeout: int = 60, env: dict | None = None, cwd: str | None = None):
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def hc_json(hc_bin: str, args: list[str], timeout: int = 60):
    proc = run_proc([hc_bin, *args, "--json"], timeout=timeout)
    if proc.returncode != 0:
        raise Fail(f"hc {' '.join(args)} 失败 rc={proc.returncode}: {(proc.stderr or proc.stdout).strip()[:400]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise Fail(f"hc {' '.join(args)} 输出不是 JSON: {exc}") from exc


def git(worktree: Path, *args: str) -> str:
    proc = run_proc(["git", "-C", str(worktree), *args], timeout=60)
    if proc.returncode != 0:
        raise Fail(f"git {' '.join(args)} 失败：{(proc.stderr or proc.stdout).strip()[:400]}")
    return proc.stdout.strip()


def git_abs_path(worktree: Path, rev_arg: str) -> Path:
    """`git rev-parse` 的路径输出可能是相对 worktree 的，统一解析成绝对路径。"""
    raw = git(worktree, "rev-parse", rev_arg)
    candidate = Path(raw)
    return (candidate if candidate.is_absolute() else worktree / candidate).resolve()


def verify_omp_flags(omp_bin: str, flags: list[str]) -> list[str]:
    """fail closed：每个要发的 flag 必须在运行时 `omp --help` 里出现，否则不发。"""
    proc = run_proc([omp_bin, "--help"], timeout=60)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise Fail(f"`{omp_bin} --help` 失败（rc={proc.returncode}），无法核对 flag，fail closed")
    help_text = proc.stdout
    problems = []
    for flag in flags:
        head = flag.split("=", 1)[0]
        if head.startswith("--") and head not in help_text:
            problems.append(f"omp --help 中没有 {head}")
    return problems


# --------------------------------------------------------------------------- preflight


def preflight(spec: dict, run_dir: Path, guard_path: Path, hc_bin: str, omp_bin: str, bun_bin: str) -> list[dict]:
    checks: list[dict] = []

    def record(cid: str, ok: bool, detail: str) -> None:
        checks.append({"id": cid, "ok": ok, "detail": detail})

    problems = validate_spec(spec)
    record("spec", not problems, "; ".join(problems) or "ok")
    if problems:
        return checks

    guard_ok = guard_path.is_absolute() and guard_path.is_file()
    record("guard-file", guard_ok, str(guard_path))
    if guard_ok:
        proc = run_proc([bun_bin, str(guard_path)], timeout=120, env={**os.environ, "ALMA_OMP_GUARD_SELFTEST": "1"})
        ok = proc.returncode == 0 and "selftest OK" in proc.stdout
        record("guard-selftest", ok, f"rc={proc.returncode} {proc.stdout.strip().splitlines()[-1:] or ''}")
    else:
        record("guard-selftest", False, "守卫文件缺失，无法自检")

    record("hc-present", shutil.which(hc_bin) is not None or Path(hc_bin).is_file(), hc_bin)
    record("omp-present", shutil.which(omp_bin) is not None or Path(omp_bin).is_file(), omp_bin)

    try:
        flag_problems = verify_omp_flags(omp_bin, build_omp_flags(spec, run_dir, guard_path))
        record("omp-flags", not flag_problems, "; ".join(flag_problems) or "ok")
    except Fail as exc:
        record("omp-flags", False, str(exc))

    worktree = Path(spec["worktree"])
    try:
        toplevel = Path(git(worktree, "rev-parse", "--show-toplevel")).resolve()
        record("worktree-toplevel", toplevel == worktree.resolve(), f"{toplevel}")
        git_dir = git_abs_path(worktree, "--git-dir")
        common = git_abs_path(worktree, "--git-common-dir")
        record("worktree-isolated", git_dir != common, f"git_dir={git_dir} common={common}")
        branch = git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
        record("branch", branch == spec["branch"] and branch not in PROTECTED_BRANCHES, branch)
        dirty = git(worktree, "status", "--porcelain")
        record("clean-tree", dirty == "", dirty[:200] or "clean")
        record("starting-sha", True, git(worktree, "rev-parse", "HEAD"))
    except Fail as exc:
        record("worktree", False, str(exc))

    try:
        inside = run_dir.resolve() == worktree.resolve() or str(run_dir.resolve()).startswith(str(worktree.resolve()) + os.sep)
        record("run-dir-outside-worktree", not inside, str(run_dir))
        guard_inside = str(guard_path.resolve()).startswith(str(worktree.resolve()) + os.sep)
        record("guard-outside-worktree", not guard_inside, str(guard_path))
        receipt = run_dir / "guard-receipt.json"
        record("receipt-absent", not receipt.exists(), str(receipt))
    except OSError as exc:
        record("run-dir", False, str(exc))

    return checks


def preflight_ok(checks: list[dict]) -> bool:
    return all(item["ok"] for item in checks)


# --------------------------------------------------------------------------- receipt


def terminal_argv_tokens(terminal: dict) -> list[str]:
    tokens: list[str] = []
    for source in (terminal.get("argv"), (terminal.get("foreground") or {}).get("argv")):
        if isinstance(source, list):
            tokens += [str(item) for item in source]
    return tokens


def argv_has_guard(tokens: list[str], guard_path: Path) -> bool:
    """带值 flag 以 `--flag=value` 发出，所以同时接受裸路径与 `…=<路径>` 两种 token。"""
    guard = str(guard_path)
    return any(token == guard or token.endswith("=" + guard) for token in tokens)


def validate_receipt(
    receipt_path: Path,
    spec: dict,
    guard_path: Path,
    guard_sha: str,
    terminal: dict,
    dispatched_at: float,
) -> tuple[bool, list[str], dict]:
    problems: list[str] = []
    if not receipt_path.is_file():
        return False, [f"receipt 不存在：{receipt_path}"], {}
    try:
        receipt = load_json(receipt_path)
    except Fail as exc:
        return False, [str(exc)], {}
    if not isinstance(receipt, dict):
        return False, ["receipt 不是 JSON object"], {}

    if receipt.get("schema") != GUARD_SCHEMA:
        problems.append(f"receipt.schema 不是 {GUARD_SCHEMA}")
    if receipt.get("guard_sha256") != guard_sha:
        problems.append("receipt.guard_sha256 与本次挂载的守卫文件不一致")
    for key, expected in (
        ("run_id", spec["run_id"]),
        ("lane_id", spec["lane_id"]),
        ("attempt", spec.get("attempt", 1)),
    ):
        if receipt.get(key) != expected:
            problems.append(f"receipt.{key}={receipt.get(key)!r} 与 spec {expected!r} 不符")
    try:
        if Path(str(receipt.get("cwd", ""))).resolve() != Path(spec["worktree"]).resolve():
            problems.append(f"receipt.cwd={receipt.get('cwd')!r} 不是 lane worktree")
    except OSError as exc:
        problems.append(f"receipt.cwd 无法解析：{exc}")
    if receipt.get("allow_paths") != spec["allow_paths"]:
        problems.append("receipt.allow_paths 与 spec 不一致")
    if bool(receipt.get("allow_bash")) != bool(spec.get("bash")):
        problems.append("receipt.allow_bash 与 spec 不一致")
    try:
        created = datetime.datetime.fromisoformat(str(receipt.get("created_at", ""))).timestamp()
        if created < dispatched_at - 5:
            problems.append("receipt 早于本次派发（陈旧 receipt）")
    except ValueError:
        problems.append("receipt.created_at 不可解析")

    tokens = terminal_argv_tokens(terminal)
    if not argv_has_guard(tokens, guard_path):
        problems.append("pane argv 中没有本次挂载的守卫路径")
    foreground = terminal.get("foreground") or {}
    pid = foreground.get("pid")
    if pid is None:
        problems.append("hc 未报告 foreground.pid，无法确认守卫进程（fail closed）")
    elif receipt.get("pid") != pid:
        problems.append(f"receipt.pid={receipt.get('pid')} 与 pane foreground.pid={pid} 不符")

    return not problems, problems, receipt


# --------------------------------------------------------------------------- delivery


def normalize_lines(text: str) -> list[str]:
    out = []
    for raw in text.splitlines():
        line = ANSI_RE.sub("", raw)
        out.append(EDGE_RE.sub("", line))
    return out


def is_omp_residue(line: str) -> str | None:
    """整行是否是 omp TUI 的提示句 / 状态栏残行；是则返回规则名（用于剔除）。"""
    stripped = line.strip()
    if not stripped:
        return None
    for name, pattern in OMP_RESIDUE_RULES:
        if pattern.match(stripped):
            return name
    return None


def strip_omp_residue(text: str) -> str:
    """从一段文本（字段值）里剥掉 omp 的提示句。

    真实第二轮 harvest 里，omp 的提示句「Read brief.txt and execute instructions」
    被并进了最后一个字段（t）的值；它既可能单独成行，也可能跟在值后面同一行，
    所以行级过滤之外还要做值级剥离。
    """
    if not text:
        return ""
    cleaned = text
    for _ in range(4):
        new = OMP_HINT_INLINE_RE.sub("", cleaned)
        if new == cleaned:
            break
        cleaned = new
    # 剥掉提示句后残留的连接符与空白（只动分隔符，不动工人正文的措辞）
    cleaned = re.sub(r"^[\s;,]+", "", cleaned)
    cleaned = re.sub(r"[ \t]*;[ \t]*;[ \t]*", "; ", cleaned)
    cleaned = re.sub(r"[ \t]*;[ \t]*$", "", cleaned)
    return cleaned.strip()


def clean_value(text: str) -> str:
    """字段值清洗：整段是 omp 残留（提示句 / 状态栏残行）就整段丢掉，否则只剥提示句。"""
    if not text:
        return ""
    if is_omp_residue(text):
        return ""
    return strip_omp_residue(text)


def parse_fields(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """把状态行之后的消息体解析成 {字段名: 值}。

    规则（每条都来自真实 omp 产出的写法）：
      1. `标签:` 独占一行、值在后面的列表/缩进行 → 那些行作为该字段的值；
      2. 标签可带括号补充说明（`checks（bash 已禁用）:`）→ 括号只是说明，字段名仍是括号前的名字；
      3. 列表项（`- x` / `1. x` / `* x`）是值的一种，列表标记不计入值；
      4. 多行值合并成一段文本（用 `; ` 连接）；
      5. 标签与值同行时，行内值优先，其后的续行追加在后；
      6. TUI 边框/状态栏等界面残留不作为值（否则会污染最后一个字段）；
      7. omp 的提示句（`Read brief.txt and execute instructions`）与纯状态栏残行（`8.8s · 1.1K tok this turn`）
         同样剔除：整行命中就丢行，整段值命中就丢这段；值里若嵌着提示句也一并剥掉
         （否则会被并进最后一个字段的值）；
      8. 剔除后必填字段变空 → 值算空（调用方按「缺失」处理，仍然 fail closed）；
      9. 字段存在但取不到任何非空内容 → 值为空字符串（调用方按「缺失」处理，仍然 fail closed）。
    """
    fields: dict[str, str] = {}
    order: list[str] = []
    current: str | None = None
    inline = ""
    items: list[str] = []

    def flush() -> None:
        nonlocal current, inline, items
        if current is None:
            return
        parts: list[str] = []
        cleaned_inline = clean_value(inline)
        if cleaned_inline:
            parts.append(cleaned_inline)
        for item in items:
            cleaned = clean_value(item)
            if cleaned:
                parts.append(cleaned)
        fields[current] = "; ".join(parts)
        current, inline, items = None, "", []

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if CHROME_RE.search(line):
            continue  # 界面残留，不是字段值
        if is_omp_residue(line):
            continue  # omp 提示句 / 状态栏残行，不是工人交付内容
        item = LIST_ITEM_RE.match(line)
        if item and current is not None:
            items.append(item.group("text"))
            continue
        label = FIELD_LABEL_RE.match(line)
        if label:
            flush()
            current = label.group("label").lower()
            inline = label.group("value")
            order.append(current)
            continue
        if current is not None:
            items.append(line)
    flush()
    return fields, order


def parse_delivery(text: str, require: tuple[str, ...] = ("starting_sha", "checks")) -> dict:
    """只认 `DONE:` / `BLOCKED:` 首字符状态行；自然语言「完成」返回 verdict=none。

    `require` 是 DONE 的必填字段：bash 开启时要求 starting_sha + checks；
    bash 禁用时工人取不到 starting_sha（无法跑 git），改要求 changed_files + checks。
    必填字段取不到非空值（含「字段存在但为空」）一律 unparsed（fail closed）。
    """
    lines = normalize_lines(text)
    hits = [(i, line) for i, line in enumerate(lines) if STATUS_RE.match(line)]
    if not hits:
        return {"verdict": "none", "reason": "未出现 DONE:/BLOCKED: 状态行", "fields": {}}
    index, line = hits[-1]
    kind, rest = STATUS_RE.match(line).groups()
    fields, order = parse_fields(lines[index + 1 :])
    if kind == "DONE":
        missing = [key for key in require if not fields.get(key)]
        if missing:
            empty = [key for key in missing if key in fields]
            reason = f"DONE 缺字段 {missing}"
            if empty:
                reason += f"（其中 {empty} 存在但为空值）"
            return {
                "verdict": "unparsed",
                "reason": reason,
                "status_line": line,
                "fields": fields,
                "field_order": order,
                "missing": missing,
                "empty_fields": empty,
            }
        return {"verdict": "done", "status_line": line, "rest": rest, "fields": fields, "field_order": order}
    missing = [key for key in ("question", "recommended") if not fields.get(key)]
    if missing:
        empty = [key for key in missing if key in fields]
        reason = f"BLOCKED 缺 {missing}"
        if empty:
            reason += f"（其中 {empty} 存在但为空值）"
        return {
            "verdict": "unparsed",
            "reason": reason,
            "status_line": line,
            "fields": fields,
            "field_order": order,
            "missing": missing,
            "empty_fields": empty,
        }
    return {"verdict": "blocked", "status_line": line, "rest": rest, "fields": fields, "field_order": order}


# --------------------------------------------------------------------------- state


def load_state(run_dir: Path) -> dict:
    path = run_dir / "state.json"
    if not path.is_file():
        raise Fail(f"state 不存在：{path}（先跑 dispatch）")
    state = load_json(path)
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        raise Fail(f"state schema 不是 {SCHEMA}")
    return state


def save_state(run_dir: Path, state: dict) -> None:
    state["updated_at"] = now_iso()
    atomic_write(run_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- commands


def cmd_brief(args) -> int:
    spec = load_spec(Path(args.lane))
    problems = validate_spec(spec)
    if problems:
        raise Fail("lane spec 不合法：" + "; ".join(problems))
    sys.stdout.write(build_brief(spec))
    return 0


def cmd_preflight(args) -> int:
    spec = load_spec(Path(args.lane))
    checks = preflight(spec, Path(args.run_dir), Path(args.guard), args.hc, args.omp, args.bun)
    sys.stdout.write(json.dumps({"ok": preflight_ok(checks), "checks": checks}, ensure_ascii=False, indent=2) + "\n")
    return 0 if preflight_ok(checks) else EXIT_FAIL


def build_plan(spec: dict, run_dir: Path, guard_path: Path, hc_bin: str) -> dict:
    brief = build_brief(spec)
    brief_path = run_dir / "brief.txt"
    return {
        "terminal_name": terminal_name(spec),
        "hc_argv": build_hc_argv(spec, run_dir, guard_path, hc_bin),
        "space": space_audit(spec),
        "env": build_env(spec, run_dir, guard_path),
        "guard": {"path": str(guard_path), "sha256": sha256_file(guard_path) if guard_path.is_file() else None},
        "brief_path": str(brief_path),
        "send_text": send_text(spec, brief_path, brief),
        "receipt_path": str(run_dir / "guard-receipt.json"),
    }


def cmd_plan(args) -> int:
    spec = load_spec(Path(args.lane))
    problems = validate_spec(spec)
    if problems:
        raise Fail("lane spec 不合法：" + "; ".join(problems))
    plan = build_plan(spec, Path(args.run_dir), Path(args.guard), args.hc)
    sys.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    return 0


def hc_probe(hc_bin: str, target: str) -> tuple[str, str]:
    """返回 ("present" | "absent" | "unknown", 证据)。

    只有 hc 明确报 not_found 才算 absent；任何其它失败（core 不可用、超时、输出异常）
    一律算 unknown，调用方必须按 fail closed 处理，不能把「hc 坏了」当成「pane 已回收」。
    """
    proc = run_proc([hc_bin, "get", target, "--json"], timeout=60)
    blob = ((proc.stderr or "") + (proc.stdout or "")).strip()
    if proc.returncode == 0:
        return "present", blob[:200]
    if "not_found" in blob:
        return "absent", blob[:200]
    return "unknown", f"rc={proc.returncode} {blob[:200]}"


def reclaim_terminal(hc_bin: str, state: dict, run_dir: Path, phase: str) -> tuple[bool, str]:
    terminal = state.get("terminal") or {}
    target = terminal.get("address") or terminal.get("name")
    if not target:
        return True, "无登记 pane"
    evidence = []
    for verb in ("kill", "rm"):
        proc = run_proc([hc_bin, verb, target, "--json"], timeout=60)
        evidence.append(f"{verb} rc={proc.returncode}")
    verdict, probe = hc_probe(hc_bin, target)
    evidence.append(f"get={verdict}")
    if verdict != "absent":
        reason = "pane 仍在" if verdict == "present" else "hc get 结果不可判定（fail closed，不当作 not_found）"
        append_decision(run_dir, phase, "reclaim", reason, "; ".join(evidence) + f"; {probe}", "DIRTY")
        return False, f"pane {target} 回收未确认：{reason}"
    append_decision(run_dir, phase, "reclaim", "kill+rm 后 hc get 明确 not_found", "; ".join(evidence), "CLEAN")
    state.setdefault("terminal", {})["reclaimed"] = True
    state["terminal"]["reclaim_evidence"] = "; ".join(evidence)
    return True, "ok"


def refuse_brief(args, state: dict, run_dir: Path, stage: str, reason: str, problems: list[str]) -> int:
    """守卫证据不足时：记决策 → 标 blocked → 回收 pane → 非 0 退出。绝不在证据不足时投递 brief。"""
    append_decision(run_dir, "dispatch", "refuse-brief", reason, json.dumps(problems, ensure_ascii=False), "BLOCKED")
    state["status"] = "blocked"
    state.setdefault("blockers", []).append(f"{stage}: " + "; ".join(problems))
    save_state(run_dir, state)
    reclaimed, detail = reclaim_terminal(args.hc, state, run_dir, "dispatch")
    save_state(run_dir, state)
    sys.stdout.write(
        json.dumps(
            {"ok": False, "stage": stage, "problems": problems, "reclaimed": reclaimed, "detail": detail},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return EXIT_FAIL


def cmd_dispatch(args) -> int:
    spec = load_spec(Path(args.lane))
    run_dir = Path(args.run_dir)
    guard_path = Path(args.guard)
    if not args.execute:
        return cmd_plan(args)

    with run_lock(run_dir, args.owner):
        checks = preflight(spec, run_dir, guard_path, args.hc, args.omp, args.bun)
        if not preflight_ok(checks):
            failed = [item for item in checks if not item["ok"]]
            append_decision(run_dir, "dispatch", "refuse", "preflight 未过（fail closed）", json.dumps(failed, ensure_ascii=False), "REFUSED")
            sys.stdout.write(json.dumps({"ok": False, "stage": "preflight", "checks": checks}, ensure_ascii=False, indent=2) + "\n")
            return EXIT_FAIL

        state_path = run_dir / "state.json"
        if state_path.is_file():
            existing = load_state(run_dir)
            if existing.get("attempt", 1) >= spec.get("attempt", 1):
                raise Fail(
                    f"幂等拒绝：state 已存在且 attempt={existing.get('attempt')} >= {spec.get('attempt', 1)}（重投须递增 attempt 并带合并 brief）"
                )
            previous = existing.get("terminal") or {}
            previous_target = previous.get("address") or previous.get("name")
            if previous_target and not previous.get("reclaimed"):
                verdict, probe = hc_probe(args.hc, previous_target)
                if verdict != "absent":
                    raise Fail(
                        f"上一轮 pane {previous_target} 仍未回收（hc get={verdict}），拒绝并行再派一轮；先跑 reclaim。证据：{probe[:200]}"
                    )

        worktree = Path(spec["worktree"])
        state = {
            "schema": SCHEMA,
            "run_id": spec["run_id"],
            "lane_id": spec["lane_id"],
            "attempt": spec.get("attempt", 1),
            "status": "planned",
            "worktree": str(worktree),
            "branch": spec["branch"],
            "starting_sha": git(worktree, "rev-parse", "HEAD"),
            "guard": {"path": str(guard_path), "sha256": sha256_file(guard_path)},
            "allow_paths": spec["allow_paths"],
            "allow_bash": bool(spec.get("bash")),
            "max_wall_minutes": spec.get("max_wall_minutes", 30),
            "acceptance": list(spec["acceptance"]),
            "space": space_audit(spec),
            "lane_sha256": spec_sha256(spec),
            "history": [],
        }
        atomic_write(run_dir / "lane.json", json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
        brief = build_brief(spec)
        atomic_write(run_dir / "brief.txt", brief)
        save_state(run_dir, state)

        argv = build_hc_argv(spec, run_dir, guard_path, args.hc)
        dispatched_at = time.time()
        proc = run_proc(argv, timeout=120)
        if proc.returncode != 0:
            state["status"] = "failed"
            state.setdefault("blockers", []).append(f"hc run rc={proc.returncode}: {(proc.stderr or proc.stdout)[:400]}")
            save_state(run_dir, state)
            raise Fail(f"hc run 失败 rc={proc.returncode}: {(proc.stderr or proc.stdout)[:400]}")
        try:
            terminal = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            state["status"] = "failed"
            state.setdefault("blockers", []).append(f"hc run 输出非 JSON: {exc}")
            save_state(run_dir, state)
            raise Fail(f"hc run 输出非 JSON: {exc}") from exc

        state["terminal"] = {"address": terminal.get("address"), "name": terminal.get("name") or terminal_name(spec)}
        state["status"] = "dispatched"
        state["dispatched_at"] = now_iso()
        save_state(run_dir, state)

        receipt_path = run_dir / "guard-receipt.json"
        deadline = time.time() + args.receipt_timeout
        session_start_deadline = min(deadline, time.time() + args.session_start_timeout)
        ok, problems, receipt = False, ["等待 receipt 超时"], {}
        while True:
            try:
                current = hc_json(args.hc, ["get", state["terminal"]["address"] or state["terminal"]["name"]])
            except Fail as exc:
                problems = [f"hc get 失败：{exc}"]
                break
            ok, problems, receipt = validate_receipt(
                receipt_path, spec, guard_path, state["guard"]["sha256"], current, dispatched_at
            )
            if not ok:
                if receipt_path.is_file():
                    break  # receipt 存在但校验不过：不再重试，直接 fail closed
                if time.time() >= deadline:
                    break
                time.sleep(args.poll_interval)
                continue
            # receipt 已合格：再给 session_start 一点时间，把「模块被加载」升级为「handler 被运行时调用过」。
            if receipt.get("session_start_seen") is True or time.time() >= session_start_deadline:
                break
            time.sleep(args.poll_interval)

        if not ok:
            return refuse_brief(args, state, run_dir, "receipt", "守卫 receipt 未通过校验，禁止投递 brief（fail closed）", problems)

        session_start_seen = receipt.get("session_start_seen") is True
        if args.require_session_start and not session_start_seen:
            return refuse_brief(
                args,
                state,
                run_dir,
                "session-start",
                "receipt 无 session_start_seen：无法证明运行时调用了守卫 handler（--require-session-start）",
                [f"receipt={receipt_path}", f"等 {args.session_start_timeout}s 仍未见 session_start"],
            )

        state["guard"]["receipt"] = receipt
        state["guard"]["verified_at"] = now_iso()
        state["guard"]["session_start_seen"] = session_start_seen
        save_state(run_dir, state)
        if not session_start_seen:
            append_decision(
                run_dir,
                "dispatch",
                "guard-session-start-unseen",
                "receipt 只证明守卫模块被加载并执行，未证明运行时调用了它的 handler（未开 --require-session-start，继续）",
                f"receipt={receipt_path}",
                "WARN",
            )

        text = send_text(spec, run_dir / "brief.txt", brief)
        send_argv = [args.hc, "send", state["terminal"]["address"] or state["terminal"]["name"], text, "--json"]
        if "--force" in send_argv:
            raise Fail("内部错误：send 不得使用 --force（可能顶掉确认框）")
        proc = run_proc(send_argv, timeout=120)
        started = None
        if proc.returncode == 0:
            try:
                started = json.loads(proc.stdout).get("started")
            except json.JSONDecodeError:
                started = None
        if proc.returncode != 0 or started is False:
            reason = f"hc send rc={proc.returncode} started={started}: {(proc.stderr or proc.stdout)[:300]}"
            append_decision(run_dir, "dispatch", "send-failed", reason, "", "BLOCKED")
            state["status"] = "blocked"
            state.setdefault("blockers", []).append(reason)
            save_state(run_dir, state)
            reclaimed, detail = reclaim_terminal(args.hc, state, run_dir, "dispatch")
            save_state(run_dir, state)
            sys.stdout.write(json.dumps({"ok": False, "stage": "send", "reason": reason, "reclaimed": reclaimed, "detail": detail}, ensure_ascii=False, indent=2) + "\n")
            return EXIT_FAIL
        if started is None:
            # hc 的 started=null 表示「程序不上报状态，谁也说不准」：既不能当成功继续，
            # 也不该回收 pane（它可能已经在干活）。保留现场，不重复投递，不标记 running。
            reason = "hc send 未确认送达（started=null：程序未上报状态）；保留 pane，不重复投递，不标记 running"
            append_decision(run_dir, "dispatch", "send-unconfirmed", reason, (proc.stdout or "")[:300], "BLOCKED")
            state["status"] = "blocked"
            state["brief_delivery_confirmed"] = False
            state.setdefault("blockers", []).append(reason)
            save_state(run_dir, state)
            sys.stdout.write(
                json.dumps({"ok": False, "stage": "send-unconfirmed", "reason": reason, "reclaimed": False}, ensure_ascii=False, indent=2) + "\n"
            )
            return EXIT_FAIL

        state["status"] = "running"
        state["brief_delivery"] = spec.get("brief_delivery", "file")
        state["brief_delivery_confirmed"] = True
        state["brief_sent_at"] = now_iso()
        append_decision(run_dir, "dispatch", "brief-sent", "receipt 校验通过后投递 brief", f"guard_sha256={state['guard']['sha256']}", "RUNNING")
        save_state(run_dir, state)
        sys.stdout.write(json.dumps({"ok": True, "state": state}, ensure_ascii=False, indent=2) + "\n")
        return 0


def cmd_harvest(args) -> int:
    run_dir = Path(args.run_dir)
    with run_lock(run_dir, args.owner):
        state = load_state(run_dir)
        terminal = state.get("terminal") or {}
        target = terminal.get("address") or terminal.get("name")
        if not target or terminal.get("reclaimed"):
            raise Fail("没有可收割的 pane（未派发或已回收）")
        current = hc_json(args.hc, ["get", target])
        read = hc_json(args.hc, ["read", target, "--lines", str(args.lines)])
        text = read.get("text") if isinstance(read, dict) else None
        if not isinstance(text, str):
            raise Fail("hc read 未返回文本，无法判定交付")
        require = ("starting_sha", "checks") if state.get("allow_bash") else ("changed_files", "checks")
        parsed = parse_delivery(text, require=require)
        read_complete = read.get("complete")
        if read_complete is False:
            # hc read 对全屏 app 在 working/blocked/error 时只给屏幕（complete=false）。
            # 截断的屏幕不能当交付证据：降级为 incomplete，交人工看 delivery-*.txt。
            parsed = {
                **parsed,
                "parsed_verdict": parsed["verdict"],
                "verdict": "incomplete",
                "reason": f"hc read 不完整（how={read.get('how')} why={read.get('why')}），拒绝判定交付",
            }
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        evidence_path = run_dir / f"delivery-{stamp}.txt"
        atomic_write(evidence_path, text)
        state["delivery"] = {
            "verdict": parsed["verdict"],
            "parsed_verdict": parsed.get("parsed_verdict", parsed["verdict"]),
            "reason": parsed.get("reason"),
            "status_line": parsed.get("status_line"),
            "fields": parsed.get("fields", {}),
            "field_order": parsed.get("field_order", []),
            "missing": parsed.get("missing", []),
            "empty_fields": parsed.get("empty_fields", []),
            "required_fields": list(require),
            "evidence": str(evidence_path),
            "harvested_at": now_iso(),
            "pane_status": current.get("status"),
            "pane_turn": current.get("turn"),
            "read_complete": read_complete,
            "read_how": read.get("how"),
            "read_why": read.get("why"),
        }
        state["status"] = "harvested"
        append_decision(
            run_dir,
            "harvest",
            f"delivery={parsed['verdict']}",
            parsed.get("reason") or "状态行解析结果",
            str(evidence_path),
            parsed["verdict"],
        )
        save_state(run_dir, state)
        sys.stdout.write(json.dumps(state["delivery"], ensure_ascii=False, indent=2) + "\n")
        return 0 if parsed["verdict"] in {"done", "blocked"} else EXIT_FAIL


def cmd_verify(args) -> int:
    run_dir = Path(args.run_dir)
    with run_lock(run_dir, args.owner):
        state = load_state(run_dir)
        spec = load_json(run_dir / "lane.json")
        worktree = Path(state["worktree"])

        def refuse(stage: str, reason: str, evidence: str = "", extra: dict | None = None) -> int:
            append_decision(run_dir, "verify", f"refuse:{stage}", reason, evidence, "REFUSED")
            state.setdefault("blockers", []).append(f"verify: {reason}")
            state["verify_refusal"] = {"stage": stage, "reason": reason, "evidence": evidence[:4000], "at": now_iso()}
            payload = {"ok": False, "stage": stage, "reason": reason, "evidence": evidence}
            payload.update(extra or {})
            save_state(run_dir, state)
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return EXIT_FAIL

        # run_dir 在 worktree 之外，bash 开启的 lane 里工人可改写它；所以派发时留的副本与哈希必须对得上，
        # 并且这里重新过一遍 validate_spec（否则改写 lane.json 就能换掉 acceptance / 抹掉拒绝表）。
        problems = validate_spec(spec)
        if problems:
            return refuse("spec", "run_dir/lane.json 未通过校验（可能被改写）：" + "; ".join(problems))
        if state.get("acceptance") != spec["acceptance"]:
            return refuse(
                "acceptance-drift",
                "lane.json 的 acceptance 与派发时记录不一致",
                json.dumps({"state": state.get("acceptance"), "lane": spec["acceptance"]}, ensure_ascii=False),
            )
        recorded_sha = state.get("lane_sha256")
        if recorded_sha and recorded_sha != spec_sha256(spec):
            return refuse("lane-drift", "lane.json 的内容哈希与派发时记录不一致")

        try:
            branch = git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
        except Fail as exc:
            return refuse("branch", f"读不到当前分支：{exc}")
        if branch != spec["branch"] or branch in PROTECTED_BRANCHES:
            return refuse("branch", f"当前分支 {branch} 不是 lane 分支 {spec['branch']}（拒绝在受保护分支上验收）")
        try:
            git_dir = git_abs_path(worktree, "--git-dir")
            common_dir = git_abs_path(worktree, "--git-common-dir")
        except Fail as exc:
            return refuse("worktree", f"读不到 git 目录：{exc}")
        if git_dir == common_dir:
            return refuse("worktree", "worktree 不再是独立 worktree（git-dir 与 common-dir 相同）")

        starting = state.get("starting_sha")
        try:
            head_sha = git(worktree, "rev-parse", "HEAD")
        except Fail as exc:
            return refuse("head", f"读不到 HEAD：{exc}")
        if starting:
            ancestry = run_proc(["git", "-C", str(worktree), "merge-base", "--is-ancestor", starting, head_sha], timeout=60)
            if ancestry.returncode != 0:
                return refuse(
                    "history",
                    f"starting_sha {starting} 不是 HEAD {head_sha} 的祖先（历史被改写）",
                    ((ancestry.stderr or "") + (ancestry.stdout or ""))[:400],
                )

        # ---- 第 1 步：独立复跑 acceptance ----------------------------------
        # acceptance 与「工作树是否洁净」是两件事：脏树只是不允许绑 head_sha，
        # 不能因此跳过复跑（否则编排者根本拿不到验收结论，只能看到一句 clean-tree 拒绝）。
        env = None if args.inherit_env else verify_env()
        results = []
        for index, command in enumerate(spec["acceptance"], start=1):
            proc = run_proc(["/bin/bash", "-lc", command], timeout=args.timeout, cwd=str(worktree), env=env)
            log = run_dir / f"acceptance-{index}.log"
            atomic_write(log, f"$ {command}\nrc={proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n")
            results.append(
                {
                    "command": command,
                    "rc": proc.returncode,
                    "log": str(log),
                    "tail": (proc.stdout + proc.stderr).strip()[-400:],
                }
            )
        verdict = "pass" if all(item["rc"] == 0 for item in results) else "fail"
        acceptance_report = {"verdict": verdict, "checks": results}
        acceptance_env = "inherited" if args.inherit_env else "scrubbed"

        # ---- 第 2 步：判定工作树洁净度 --------------------------------------
        dirty = git(worktree, "status", "--porcelain")
        if dirty:
            stat = run_proc(["git", "-C", str(worktree), "diff", "--stat"], timeout=60).stdout
            evidence = f"git status --short:\n{dirty}\n\ngit diff --stat:\n{stat}"
            reason = (
                "工作树脏，未绑定 head_sha（acceptance 已复跑，结论见 acceptance 字段；"
                "脏树只影响 head_sha 绑定，不等于已验收）"
            )
            append_decision(
                run_dir,
                "verify",
                "dirty-tree",
                f"acceptance={verdict}；工作树脏，禁止绑 head_sha（先取证再归类）",
                evidence,
                "REFUSED",
            )
            state.setdefault("blockers", []).append("verify: 工作树脏，未绑定 head_sha")
            state["dirty_evidence"] = evidence[:4000]
            state["verification"] = {
                "verdict": "refused",
                "acceptance": acceptance_report,
                "acceptance_passed": verdict == "pass",
                "acceptance_env": acceptance_env,
                "checks": results,
                "tree_clean": False,
                "head_sha_bound": False,
                "head_sha": None,
                "branch": branch,
                "verified_at": now_iso(),
            }
            state["status"] = "dirty"
            save_state(run_dir, state)
            sys.stdout.write(
                json.dumps(
                    {
                        "ok": False,
                        "stage": "clean-tree",
                        "reason": reason,
                        "evidence": evidence,
                        "verdict": "refused",
                        "acceptance": acceptance_report,
                        "acceptance_passed": verdict == "pass",
                        "acceptance_env": acceptance_env,
                        "tree_clean": False,
                        "head_sha_bound": False,
                        "head_sha": None,
                        "branch": branch,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
            return EXIT_FAIL

        # ---- 第 3 步：洁净且 acceptance 通过 → 绑定 head_sha -----------------
        state["verification"] = {
            "head_sha": head_sha,
            "verdict": verdict,
            "acceptance": acceptance_report,
            "acceptance_passed": verdict == "pass",
            "acceptance_env": acceptance_env,
            "checks": results,
            "tree_clean": True,
            "head_sha_bound": True,
            "branch": branch,
            "verified_at": now_iso(),
        }
        state["status"] = "verified" if verdict == "pass" else "failed"
        delivery = state.get("delivery") or {}
        claimed = (delivery.get("fields") or {}).get("starting_sha")
        note = ""
        if claimed and claimed != state.get("starting_sha"):
            note = f"；注意：交付声明的 starting_sha={claimed} 与派发时记录 {state.get('starting_sha')} 不一致"
        append_decision(
            run_dir,
            "verify",
            f"verdict={verdict}",
            "DONE 是 claim：编排者复跑 acceptance" + note,
            f"head_sha={head_sha}",
            verdict,
        )
        save_state(run_dir, state)
        sys.stdout.write(json.dumps(state["verification"], ensure_ascii=False, indent=2) + "\n")
        return 0 if verdict == "pass" else EXIT_FAIL


def cmd_reclaim(args) -> int:
    run_dir = Path(args.run_dir)
    with run_lock(run_dir, args.owner):
        state = load_state(run_dir)
        previous = state.get("status")
        ok, detail = reclaim_terminal(args.hc, state, run_dir, "reclaim")
        if ok:
            state["previous_status"] = previous
            state["status"] = "reclaimed"
        save_state(run_dir, state)
        sys.stdout.write(json.dumps({"ok": ok, "detail": detail, "status": state["status"]}, ensure_ascii=False, indent=2) + "\n")
        return 0 if ok else EXIT_FAIL


def cmd_audit(args) -> int:
    """锁外只读审计：锁必须空闲、无本 run 的存活 pane、state 与 receipt 齐备。"""
    run_dir = Path(args.run_dir)
    problems: list[str] = []
    if not run_dir.is_dir():
        raise Fail(f"run_dir 不存在：{run_dir}")
    lock_path = run_dir / "orchestrator.lock"
    if lock_path.is_file():
        with lock_path.open("a+", encoding="utf-8") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
            except BlockingIOError:
                problems.append("orchestrator.lock 仍被持有")
    try:
        state = load_state(run_dir)
    except Fail as exc:
        problems.append(str(exc))
        state = {}
    if state:
        labels = [f"run={state.get('run_id')}"]
        try:
            listing = hc_json(args.hc, ["ls", "--label", labels[0]])
        except Fail as exc:
            problems.append(f"hc ls 失败，无法确认无残留 pane：{exc}")
            listing = None
        if isinstance(listing, dict):
            terminals = listing.get("terminals")
        elif isinstance(listing, list):
            terminals = listing
        else:
            terminals = None
        if listing is not None and not isinstance(terminals, list):
            problems.append("hc ls 输出结构未知，无法确认无残留 pane（fail closed）")
        elif isinstance(terminals, list) and terminals:
            problems.append(f"仍有存活 pane：{[t.get('name') or t.get('address') for t in terminals]}")
        terminal = state.get("terminal") or {}
        if terminal and not terminal.get("reclaimed"):
            problems.append("state 登记的 pane 未标记回收")
        if not (run_dir / "guard-receipt.json").is_file():
            problems.append("缺少 guard receipt（守卫生效证据）")
        if state.get("status") not in {"reclaimed", "blocked", "failed"}:
            problems.append(f"state.status={state.get('status')} 非终态")
    verdict = "CLEAN" if not problems else "DIRTY"
    sys.stdout.write(json.dumps({"verdict": verdict, "problems": problems}, ensure_ascii=False, indent=2) + "\n")
    return 0 if verdict == "CLEAN" else EXIT_FAIL


def cmd_show(args) -> int:
    state = load_state(Path(args.run_dir))
    sys.stdout.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--hc", default="hc", help="hc 可执行文件（默认 PATH 上的 hc）")
    common.add_argument("--omp", default="omp", help="omp 可执行文件（仅用于核对 --help）")
    common.add_argument("--bun", default="bun", help="bun 可执行文件（跑守卫自检）")
    default_guard = Path(__file__).resolve().parent.parent / "extensions" / "omp" / "alma-omp-guard.ts"
    common.add_argument("--guard", default=str(default_guard), help="守卫扩展绝对路径")

    sub = parser.add_subparsers(dest="command", required=True)

    brief = sub.add_parser("brief", help="打印三段式 / 合并 brief")
    brief.add_argument("--lane", required=True)
    brief.set_defaults(func=cmd_brief)

    for name, func, help_text in (
        ("preflight", cmd_preflight, "只读预检，任何一项不过即非 0"),
        ("plan", cmd_plan, "打印将要执行的 hc run argv（无副作用）"),
    ):
        p = sub.add_parser(name, help=help_text, parents=[common])
        p.add_argument("--lane", required=True)
        p.add_argument("--run-dir", required=True)
        p.set_defaults(func=func)

    dispatch = sub.add_parser("dispatch", help="派发 pane；无 --execute 时等同 plan", parents=[common])
    dispatch.add_argument("--lane", required=True)
    dispatch.add_argument("--run-dir", required=True)
    dispatch.add_argument("--owner", default="")
    dispatch.add_argument("--execute", action="store_true")
    dispatch.add_argument("--receipt-timeout", type=int, default=60)
    dispatch.add_argument("--poll-interval", type=float, default=1.0)
    dispatch.add_argument(
        "--session-start-timeout",
        type=int,
        default=10,
        help="receipt 合格后再等多久看 session_start 证据（默认 10s）",
    )
    dispatch.add_argument(
        "--require-session-start",
        action="store_true",
        help="receipt 无 session_start_seen 即拒绝投递 brief（把「模块已加载」升级为「handler 被调用过」才放行）",
    )
    dispatch.set_defaults(func=cmd_dispatch)

    harvest = sub.add_parser("harvest", help="读屏并按交付契约解析（只认 DONE:/BLOCKED:）", parents=[common])
    harvest.add_argument("--run-dir", required=True)
    harvest.add_argument("--owner", required=True)
    harvest.add_argument("--lines", type=int, default=400)
    harvest.set_defaults(func=cmd_harvest)

    verify = sub.add_parser("verify", help="编排者复跑 acceptance 并绑 head_sha", parents=[common])
    verify.add_argument("--run-dir", required=True)
    verify.add_argument("--owner", required=True)
    verify.add_argument("--timeout", type=int, default=600)
    verify.add_argument(
        "--inherit-env",
        action="store_true",
        help="acceptance 继承编排者全部环境变量（默认只给白名单；注意工人写的测试会拿到这些变量）",
    )
    verify.set_defaults(func=cmd_verify)

    reclaim = sub.add_parser("reclaim", help="kill+rm 并确认 not_found", parents=[common])
    reclaim.add_argument("--run-dir", required=True)
    reclaim.add_argument("--owner", required=True)
    reclaim.set_defaults(func=cmd_reclaim)

    audit = sub.add_parser("audit", help="锁外只读审计（CLEAN/DIRTY）", parents=[common])
    audit.add_argument("--run-dir", required=True)
    audit.set_defaults(func=cmd_audit)

    show = sub.add_parser("show", help="打印 state.json")
    show.add_argument("--run-dir", required=True)
    show.set_defaults(func=cmd_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Locked as exc:
        print(f"LOCKED: {exc}", file=sys.stderr)
        return EXIT_LOCKED
    except Fail as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return EXIT_FAIL
    except subprocess.TimeoutExpired as exc:
        print(f"FAIL: 命令超时：{exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
