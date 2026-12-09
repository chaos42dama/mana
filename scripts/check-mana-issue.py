#!/usr/bin/env python3
"""mana intake Issue 骨架校验器：6 段骨架缺项即非 0（多 lane 时另校验 Shared contracts 与 Ownership）。

用途：把 mana §1 intake 第 2 步的「Issue 定稿」变成机器可判定谓词——
进入 `/mana run` 之前先跑本脚本，`exit 0` 才可授权；非 0 回 intake 补齐。

校验 6 段：Depends on / Files / Build / Verify（须含 unit 与 live 子项，且每条子项写
「命令：」与「期望：」标签）/ Review gate（须含「实际：」证据并绑定 head SHA）/ Merge。
unit/live 子项标签中英文等价：`unit` ≡ `单元`，`live` ≡ `实盘`。当显式传入 `--multi-lane` 或正文中声明 ≥2 个 `lane-<id>` 时，
额外要求 `Shared contracts`（跨 lane 共享 API/数据契约）与 `Ownership`（lane -> 路径所有权矩阵，且禁止同一路径双写）。
markdown 标题层级不限（##/###/粗体行），大小写与空白差异不误判；缺哪段逐条点名，全部错误一次性列全。

示例：
  python3 scripts/check-mana-issue.py --self-test
  gh issue view 26 --json body -q .body | python3 scripts/check-mana-issue.py --body -
  python3 scripts/check-mana-issue.py --number 26
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

VERIFY_EVIDENCE = (
    ("命令", r"(?:命令|command)"),
    ("期望", r"(?:期望|预期|expected)"),
)
# unit/live 子项的同义写法：英文缩写与中文标签等价（#152 A/B：A 用「单元/实盘」被误拒）
SUB_SYNONYMS = {
    "unit": r"(?:\bunit\b|单元)",
    "live": r"(?:\blive\b|实盘)",
}
SUB_MARK = r"(?:\bunit\b|单元|\blive\b|实盘)"
COMMAND_LABEL = re.compile(r"(?:命令|command)", re.IGNORECASE)
# 仓库内相对路径（仅这些路径做存在性判定；用户级路径 ~/.xxx 不在仓内，不校验）
REPO_PATH = re.compile(r"(?<![\w/.-])((?:scripts|checks|tests|extensions|docs)/[A-Za-z0-9_./-]+)")
# 路径中的未替换占位符（如 ~/.config/<managed>/settings.json）
PATH_PLACEHOLDER = re.compile(r"<[^>\n]{1,60}>")
# 命令行 flag
CMD_FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
# 静态拒绝的危险命令：只匹配明确指向根/家目录/设备/受保护配置或强推/硬重置等，
# 不拦 `rm -rf "$tmp"` 这类临时目录清理（那是合法验收步骤）。
DANGEROUS_COMMANDS = (
    (r"\brm\s+(?:-[A-Za-z]+\s+)*(?:/|~|\$HOME\b|\.\.)", "删除根/家目录/上级路径"),
    # 只拦真实用户级路径（~ / $HOME / /home/<user>）；临时 HOME 里创建夹具不算
    (r"\brm\s+(?:-[A-Za-z]+\s+)*(?:[\"'])?(?:~|\$HOME|\/home\/[^\s\"'/]+)[^\s\"']*(?:settings|models|auth)\.json", "删除受保护配置"),
    (r">\s*(?:[\"'])?(?:~|\$HOME|\/home\/[^\s\"'/]+)[^\s\"']*(?:settings|models|auth)\.json", "覆盖受保护配置"),
    (r"\bgit\s+push\b[^\n]*(?:--force|-f\b)", "强制推送"),
    (r"\bgit\s+reset\s+--hard", "硬重置"),
    (r"\bsudo\b", "sudo"),
    (r"\bmkfs\b", "格式化"),
    (r"\bdd\s+if=", "dd 写盘"),
    (r"chmod\s+(?:-R\s+)?777", "chmod 777"),
    (r"\bcurl\b[^\n|]*\|\s*(?:sh|bash)\b", "curl 管道执行"),
    (r":\(\)\s*\{", "fork bomb"),
    (r">\s*/dev/(?:sd|nvme|hd)", "写块设备"),
    (r"\b(?:shutdown|reboot|poweroff)\b", "关机/重启"),
    (r"(?i:\b(?:DROP|TRUNCATE)\s+(?:TABLE|DATABASE)\b)", "破坏性 SQL"),
)
REVIEW_GATE_EVIDENCE = (
    ("实际", r"(?:实际|actual)"),
    ("SHA", r"(?:head_sha|绑定\s*SHA|\bSHA\b)"),
)

# (段名, 缺项时的最小修法提示)
SECTIONS: list[tuple[str, str]] = [
    ("Depends on", "补一段列出父 Issue 与前置依赖（无前置也写明「无」）"),
    ("Files", "补一段列出本 lane 允许改动的文件边界"),
    ("Build", "补一段写明构建/实现要点"),
    ("Verify", "补一段验收命令，且必须同时含 unit 与 live 两类子项"),
    ("Review gate", "PR 描述须贴验收实际输出"),
    ("Merge", "补一段写明合并方式与合并后清理"),
]

MULTI_LANE_SECTIONS: list[tuple[str, str]] = [
    ("Shared contracts", "多 lane 并行时须补一段跨 lane 共享 API/数据契约（无跨 lane 接口也写明「无」）"),
    ("Ownership", "多 lane 并行时须补一段 lane -> 路径所有权矩阵（禁止同一路径双写）"),
]


def normalize(text: str) -> str:
    """小写并去掉所有非字母数字字符，吸收中英文标题/空白/标点差异。"""
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())


def heading_title(line: str) -> str | None:
    """返回标题行文本；识别 `# 标题` 与整行 `**标题**` 粗体，其余返回 None。"""
    m = re.match(r"^\s*#{1,6}\s+(.+?)\s*$", line)
    if m:
        # 容忍有序编号标题（「## 4. Verify」→「Verify」），否则合法分段会被误判缺失
        return re.sub(r"^\d+(?:\.\d+)*[.)、]?\s*", "", m.group(1))
    m = re.match(r"^\s*\*\*(.+?)\*\*\s*[:：]?\s*$", line)
    if m:
        return m.group(1)
    return None


def parse_sections(body: str) -> dict[str, str]:
    """标题行 -> 该段正文（到下一个标题为止）；键为 normalize 后的标题。"""
    out: dict[str, str] = {}
    current: str | None = None
    for line in body.splitlines():
        title = heading_title(line)
        if title is not None:
            current = normalize(title)
            out[current] = ""
        elif current is not None:
            out[current] += line + "\n"
    return out


def extract_section(body: str, name: str) -> str | None:
    """按已知六段边界抽取正文：吸收段内更深子标题（Unit/Live 小节），直到下一个已知段标题。"""
    lines = body.splitlines()
    key = normalize(name)
    known = [normalize(n) for n, _ in (*SECTIONS, *MULTI_LANE_SECTIONS)]
    start = next((i for i, line in enumerate(lines) if (t := heading_title(line)) and normalize(t).startswith(key)), None)
    if start is None:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        title = heading_title(lines[i])
        if title is not None and any(normalize(title).startswith(k) for k in known):
            end = i
            break
    return "\n".join(lines[start:end])


def find_section(sections: dict[str, str], name: str) -> str | None:
    """标题 normalize 后以前缀命中段名即可（兼容「Files（边界）」等注释后缀）。"""
    key = normalize(name)
    for title, content in sections.items():
        if title.startswith(key):
            return title + "\n" + content
    return None


def is_multi_lane_body(body: str) -> bool:
    """检测正文是否声明了 ≥2 个不同的 lane-<id> 标识。"""
    lanes = {m.group(0).lower() for m in re.finditer(r"\blane-[a-z0-9_]+\b", body, re.IGNORECASE)}
    return len(lanes) >= 2


def check_ownership_conflicts(ownership_text: str) -> list[str]:
    """解析 Ownership 段中 `lane-x: path1, path2` 行，检测跨 lane 双写同一路径。"""
    path_owners: dict[str, str] = {}
    conflicts: list[str] = []
    for raw_line in ownership_text.splitlines():
        m = re.search(r"\b(lane-[a-z0-9_]+)\b\s*[:：→>-]+\s*(.+)$", raw_line.strip(), re.IGNORECASE)
        if not m:
            continue
        lane_id = m.group(1).lower()
        for token in re.split(r"[,，\s]+", m.group(2)):
            cleaned = token.strip("`'\"()[]")
            if not cleaned or cleaned in ("-", "无", "readonly"):
                continue
            prev = path_owners.get(cleaned)
            if prev and prev != lane_id:
                conflicts.append(f"`Ownership` 段存在跨 lane 双写冲突：路径 `{cleaned}` 同时被 `{prev}` 与 `{lane_id}` 声明。")
            else:
                path_owners[cleaned] = lane_id
    return conflicts


def sub_item_blocks(verify_text: str, sub: str) -> list[str]:
    """按 bullet 行切出 unit/live 子项块（到下一个子项 bullet 或段尾）。"""
    lines = verify_text.splitlines()
    def block_start(line: str) -> bool:
        """子项起始行：含 unit/live 同义标签的行（bullet、子标题或普通段落行均可）。"""
        stripped = line.lstrip()
        is_block = stripped.startswith(("#", "-", "*", "+")) or bool(re.match(r"\*\*.+\*\*", stripped))
        return is_block or bool(re.search(SUB_MARK, stripped, re.IGNORECASE))

    marks = [
        i
        for i, line in enumerate(lines)
        if block_start(line)
        and re.search(SUB_MARK, line, re.IGNORECASE)
        and not re.search(r"\bverify\b", line, re.IGNORECASE)
    ]
    starts = [i for i in marks if re.search(SUB_SYNONYMS[sub], lines[i], re.IGNORECASE)]
    blocks: list[str] = []
    for start in starts:
        end = next((i for i in marks if i > start), len(lines))
        blocks.append("\n".join(lines[start:end]))
    return blocks


def check_verify_evidence(verify_text: str) -> list[str]:
    """每条 unit/live 子项必须写「命令：」与「期望：」标签（#152 三段式）。"""
    errors: list[str] = []
    for sub, hint in (
        ("unit", "验收须含单元/自证命令（unit 或「单元」）子项"),
        ("live", "验收须含真实服务/端到端断言（live 或「实盘」）子项"),
    ):
        blocks = sub_item_blocks(verify_text, sub)
        if not blocks:
            errors.append(f"`Verify` 段缺 `{sub}` 子项：{hint}。")
            continue
        for label, pattern in VERIFY_EVIDENCE:
            if not any(re.search(pattern, block, re.IGNORECASE) for block in blocks):
                errors.append(
                    f"`Verify` 段 `{sub}` 子项缺「{label}」标签：写「{label}：<可执行命令/预期输出>」。"
                )
    return errors


def check_review_gate(text: str) -> list[str]:
    """Review gate 必须含「实际：」证据与 head SHA 绑定（#152 三段式）。"""
    errors: list[str] = []
    for label, pattern in REVIEW_GATE_EVIDENCE:
        if not re.search(pattern, text, re.IGNORECASE):
            errors.append(
                f"`Review gate` 段缺「{label}」证据：写「实际：<输出摘要>」并绑定 head_sha。"
            )
    return errors


def command_blocks(verify_text: str) -> list[str]:
    """切出每条「命令：」块（到下一条命令或下一个 unit/live 子项标记）。"""
    lines = verify_text.splitlines()

    def is_sub_marker(line: str) -> bool:
        stripped = line.lstrip()
        is_block = stripped.startswith(("#", "-", "*", "+")) or bool(re.match(r"\*\*.+\*\*", stripped))
        return is_block and bool(re.search(SUB_MARK, stripped, re.IGNORECASE))

    cmd_idx = [i for i, line in enumerate(lines) if COMMAND_LABEL.search(line)]
    sub_idx = [i for i, line in enumerate(lines) if is_sub_marker(line)]
    blocks: list[str] = []
    for pos, start in enumerate(cmd_idx):
        end = len(lines)
        if pos + 1 < len(cmd_idx):
            end = cmd_idx[pos + 1]
        later_subs = [j for j in sub_idx if j > start]
        if later_subs:
            end = min(end, later_subs[0])
        blocks.append("\n".join(lines[start:end]))
    return blocks


def check_command_executability(verify_text: str, body: str = "") -> list[str]:
    """命令存在且能跑（静态判定）：仓库路径须存在、路径不得含占位符、脚本 flag 须被支持。

    只做静态检查，**绝不执行 Issue 正文里的命令**（那是把不可信文本当任意命令执行）。
    路径/flag 现在不存在时，若在 `Files`/`Build`/`Merge` 段声明为本变更新增或修改，则放行
    （验收命令允许引用本变更计划产出的文件与 flag；未声明的“凭空命令”仍拒绝）。
    flag 只在同一行紧跟仓库脚本时判定；负例（期望报错/usage）豁免。
    """
    sections = parse_sections(body)
    files_text = find_section(sections, "Files")
    declared = files_text if files_text is not None else ""
    errors: list[str] = []
    seen: set[str] = set()
    for block in command_blocks(verify_text):
        expectations = " ".join(
            line for line in block.splitlines() if re.search(r"(?:期望|预期|expected)", line, re.IGNORECASE)
        )
        negative_case = bool(
            re.search(r"usage|非\s*0|非零|拒绝|报错|不支持|unknown|invalid|bogus", expectations, re.IGNORECASE)
        )
        for line in block.splitlines():
            # 任意路径位置里的占位符（不只仓库相对路径）：含 / 或以常见扩展名结尾
            for token in re.findall(r"[^\s'\";|&()]+", line):
                if PATH_PLACEHOLDER.search(token) and ("/" in token or re.search(r"\.(?:json|sh|md|txt|ts|mjs|py|toml|yml|yaml)$", token)):
                    msg = f"命令引用的路径 `{token}` 含未替换占位符：换成真实路径再授权。"
                    if msg not in seen:
                        seen.add(msg)
                        errors.append(msg)
            paths = {p.rstrip("`.,;:)") for p in REPO_PATH.findall(line)}
            for path in sorted(paths):
                if PATH_PLACEHOLDER.search(path):
                    msg = f"命令引用的路径 `{path}` 含未替换占位符：换成真实路径再授权。"
                elif not (REPO_ROOT / path).exists() and path not in declared:
                    msg = f"命令引用的仓库路径不存在且未在 Files 段声明：`{path}`（命令不可执行）。"
                else:
                    continue
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)
            for pattern, label in DANGEROUS_COMMANDS:
                if re.search(pattern, line):
                    msg = f"命令含危险操作（{label}）：静态拒绝，需改写成安全的验收命令。"
                    if msg not in seen:
                        seen.add(msg)
                        errors.append(msg)
            if negative_case:
                continue
            # 按 shell 分隔符切段：flag 只归属同段内的仓库脚本（`sha256sum -c --quiet` 不误算到 mana-install.sh）
            for segment in re.split(r"&&|\|\||;|\|", line):
                seg_paths = {p.rstrip("`.,;:)") for p in REPO_PATH.findall(segment)}
                for script in sorted(p for p in seg_paths if (REPO_ROOT / p).is_file()):
                    tail = segment.split(script, 1)[1]
                    for flag in CMD_FLAG.findall(tail):
                        if flag in declared:
                            continue
                        if flag not in (REPO_ROOT / script).read_text(encoding="utf-8", errors="ignore"):
                            msg = f"命令 flag `{flag}` 在引用的脚本 `{script}` 中不受支持且未在 Files 段声明（命令不可执行）。"
                            if msg not in seen:
                                seen.add(msg)
                                errors.append(msg)
    return errors


def validate(body: str, multi_lane: bool | None = None) -> list[str]:
    """返回全部错误（缺项逐条点名），空列表即通过。"""
    sections = parse_sections(body)
    errors: list[str] = []
    verify_text: str | None = None
    review_text: str | None = None
    for name, hint in SECTIONS:
        text = find_section(sections, name)
        if text is None:
            errors.append(f"缺 `{name}` 段：{hint}。")
        elif name == "Verify":
            verify_text = extract_section(body, name)
        elif name == "Review gate":
            review_text = extract_section(body, name)
    if verify_text is not None:
        errors.extend(check_verify_evidence(verify_text))
        errors.extend(check_command_executability(verify_text, body))
    if review_text is not None:
        errors.extend(check_review_gate(review_text))

    need_multi = is_multi_lane_body(body) if multi_lane is None else multi_lane
    if need_multi:
        for name, hint in MULTI_LANE_SECTIONS:
            text = find_section(sections, name)
            if text is None:
                errors.append(f"缺 `{name}` 段：{hint}。")
            elif name == "Ownership":
                errors.extend(check_ownership_conflicts(text))
    return errors


def issue_body_from_gh(number: int) -> str:
    try:
        result = subprocess.run(
            ["gh", "issue", "view", str(number), "--json", "body", "-q", ".body"],
            capture_output=True, text=True, check=True,
        )
    except FileNotFoundError as err:
        raise SystemExit("check-mana-issue: gh 不可用（未安装或不在 PATH），无法经 --number 取正文") from err
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"check-mana-issue: gh issue view {number} 失败：{exc.stderr.strip()}") from exc
    return result.stdout


def self_test() -> int:
    full = "\n".join(
        [
            "# 标题",
            "## Depends on",
            "- #12",
            "## Files（边界）",
            "- a.py",
            "### Build",
            "要点",
            "**Verify（unit、live）**",
            "- unit（lane 自证）",
            "  命令：`node checks/mana-install.check.mjs --self-test`",
            "  期望：exit 0（自证通过）",
            "- live（合成 drill）",
            "  命令：`bash scripts/mana-selftest.sh`",
            "  期望：exit 0",
            "## Review gate",
            "- 「实际：<输出摘要>」，绑定 head_sha。",
            "## Merge",
            "squash",
        ]
    )
    assert validate(full) == [], validate(full)

    for name, _ in SECTIONS:
        lines = full.splitlines()
        start = next(i for i, ln in enumerate(lines) if ln.lstrip("#* ").lower().startswith(name.lower()[:5]))
        end = next((i for i in range(start + 1, len(lines)) if heading_title(lines[i])), len(lines))
        broken = "\n".join(lines[:start] + lines[end:])
        errs = validate(broken)
        key = name.lower().replace(" ", "")
        assert errs and any(key in e.lower().replace(" ", "") for e in errs), f"缺 {name} 段未被点名：{errs}"

    no_unit = full.replace("- unit（lane 自证）\n", "")
    no_live = full.replace("- live（合成 drill）\n", "")
    assert any("unit" in e for e in validate(no_unit)), validate(no_unit)
    assert any("live" in e for e in validate(no_live)), validate(no_live)
    assert any("Verify" in e for e in validate("## Verify\n- 只有泛泛验收")), validate("## Verify\n- 只有泛泛验收")

    no_unit_cmd = full.replace("  命令：`node checks/mana-install.check.mjs --self-test`\n", "", 1)
    assert any("unit" in e and "命令" in e for e in validate(no_unit_cmd)), validate(no_unit_cmd)
    no_live_exp = full.replace("  期望：exit 0\n", "", 1)  # live 的期望行
    assert any("live" in e and "期望" in e for e in validate(no_live_exp)), validate(no_live_exp)
    placeholder = full.replace("`bash scripts/mana-selftest.sh`", "`sha256sum ~/.config/<managed>/settings.json`")
    errs_ph = validate(placeholder)
    assert any("占位符" in e for e in errs_ph), errs_ph

    missing_path = full.replace("`node checks/mana-install.check.mjs --self-test`", "`node checks/nope.check.mjs --self-test`")
    errs_path = validate(missing_path)
    assert any("路径不存在" in e for e in errs_path), errs_path
    bad_flag = full.replace("`bash scripts/mana-selftest.sh`", "`bash scripts/mana-selftest.sh --bogus-flag`")
    errs_flag = validate(bad_flag)
    assert any("不受支持" in e for e in errs_flag), errs_flag

    no_actual = full.replace("- 「实际：<输出摘要>」，绑定 head_sha。", "- PR 描述贴输出。")
    assert any("实际" in e for e in validate(no_actual)), validate(no_actual)
    no_sha = full.replace("绑定 head_sha", "贴输出")
    assert any("SHA" in e for e in validate(no_sha)), validate(no_sha)

    sections = parse_sections(full)
    assert find_section(sections, "Files") is not None  # 「Files（边界）」前缀命中

    # 多 lane 校验：含 lane-a / lane-b 时要求 Shared contracts 与 Ownership，且拦截跨 lane 路径双写
    multi_missing = full + "\n- lane-a 与 lane-b 并行\n"
    m_errs = validate(multi_missing)
    assert any("Shared contracts" in e for e in m_errs) and any("Ownership" in e for e in m_errs), m_errs

    multi_ok = (
        multi_missing
        + "## Shared contracts\n- 无跨 lane 共享可变状态\n"
        + "## Ownership\n- lane-a: scripts/a.py\n- lane-b: scripts/b.py\n"
    )
    assert validate(multi_ok) == [], validate(multi_ok)

    multi_conflict = (
        multi_missing
        + "## Shared contracts\n- 共享 state.json\n"
        + "## Ownership\n- lane-a: scripts/a.py\n- lane-b: scripts/a.py\n"
    )
    c_errs = validate(multi_conflict)
    assert any("双写冲突" in e for e in c_errs), c_errs

    print("✓ self-test ok")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="mana intake Issue 骨架校验器（缺项即非 0）")
    ap.add_argument("--body", help="Issue 正文文件路径，或 - 读 stdin")
    ap.add_argument("--number", type=int, help="经 gh issue view <N> 取正文")
    ap.add_argument("--multi-lane", action="store_true", help="强制要求多 lane 附加段（Shared contracts / Ownership）")
    ap.add_argument("--json", action="store_true", help="机器可读 JSON 输出")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return self_test()
    if args.body and args.number:
        ap.error("--body 与 --number 二选一")
    if args.number:
        body = issue_body_from_gh(args.number)
    elif args.body == "-":
        body = sys.stdin.read()
    elif args.body:
        try:
            with open(args.body, encoding="utf-8") as fh:
                body = fh.read()
        except OSError as err:
            raise SystemExit(f"check-mana-issue: 无法读取 {args.body}：{err}") from err
    else:
        ap.error("需要 --body <file|-> 或 --number <N>")

    errors = validate(body, multi_lane=True if args.multi_lane else None)
    if args.json:
        print(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    elif errors:
        print("❌ Issue 骨架缺项：")
        for e in errors:
            print(f"   - {e}")
    else:
        print("✓ Issue 骨架 6 段齐备（Depends on / Files / Build / Verify[unit,live 命令+期望] / Review gate[实际+SHA] / Merge）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
