#!/usr/bin/env python3
"""Write run state from the single-owner locked shell."""
import argparse
import contextlib
import csv
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

STATUSES = {"planned", "running", "verifying", "verified", "reclaimed", "landed", "blocked", "failed"}
COLUMNS = ["time", "phase", "decision", "reason", "evidence", "result"]
HEADER = "\t".join(COLUMNS) + "\n"


def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc


def read_tsv(path):
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream, delimiter="\t", strict=True))
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    except csv.Error as exc:
        raise ValueError(f"{path} 不是合法 TSV（引号/分隔符错误）：{exc}") from exc
    if not rows or rows[0] != COLUMNS:
        raise ValueError(f"{path} 表头必须是 6 列 {HEADER.strip()}")
    for line, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != 6:
            raise ValueError(f"{path} 第 {line} 行是 {len(row)} 列，须恰好 6 列")
    return rows


def parse_object(value):
    try:
        result = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(result, dict):
        raise ValueError("--json must be an object")
    return result


def append_decision(args):
    tsv = args.run_dir / "decisions.tsv"
    state_path = args.run_dir / "state.json"
    if not tsv.is_file():
        raise ValueError(f"{tsv} 不存在——先用 set-run --init 初始化 run")
    state = load_json(state_path)
    if not isinstance(state, dict):
        raise ValueError("state.json must contain an object")
    if not state.get("lanes"):
        raise ValueError("state.json 缺 lanes 或 lanes 为空：先在锁内写入 lanes 再追加决策")
    read_tsv(tsv)
    fields = [
        datetime.datetime.now(datetime.timezone.utc).isoformat(),
        *(value.replace("\t", " ").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "⏎")
          for value in (args.phase, args.decision, args.reason, args.evidence, args.result)),
    ]
    row = io.StringIO()
    csv.writer(row, delimiter="\t", lineterminator="\n").writerow(fields)
    with tsv.open(encoding="utf-8", newline="") as stream:
        content = stream.read()
    separator = "" if content.endswith(("\n", "\r")) else "\n"
    atomic_write(tsv, content + separator + row.getvalue())
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("mana-sync-decisions.py")), str(args.run_dir)],
            check=False,
        )
        if result.returncode == 0:
            return
        detail = f"rc={result.returncode}"
    except OSError as exc:
        detail = str(exc)
    # tsv 是权威源，行已原子落盘；投影重建失败时不得重试 append（会重复决策行）。
    raise ValueError(
        "decisions.tsv 已写入，但 decision_log 投影重建失败"
        f"（mana-sync-decisions.py {detail}）——勿重复 append-decision，"
        f"请跑 mana-sync-decisions.py {args.run_dir} 补投影"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    decision = commands.add_parser("append-decision")
    decision.add_argument("run_dir", type=Path)
    for field in ("phase", "decision", "reason", "evidence", "result"):
        decision.add_argument(f"--{field}", required=True)
    lane = commands.add_parser("set-lane")
    lane.add_argument("run_dir", type=Path)
    lane.add_argument("lane")
    lane.add_argument("--json", required=True)
    run = commands.add_parser("set-run")
    run.add_argument("run_dir", type=Path)
    run.add_argument("--json", required=True)
    run.add_argument(
        "--init",
        action="store_true",
        help="run 初始化：state.json 不存在则新建，decisions.tsv 不存在则写表头（仅在持锁 shell 内用）",
    )
    args = parser.parse_args()
    if args.command == "append-decision":
        append_decision(args)
        return
    patch = parse_object(args.json)
    state_path = args.run_dir / "state.json"
    if args.command == "set-run" and args.init:
        if not state_path.exists():
            state = {}
        else:
            state = load_json(state_path)
        tsv_path = args.run_dir / "decisions.tsv"
        if not tsv_path.exists():
            atomic_write(tsv_path, HEADER)
    else:
        state = load_json(state_path)
    if not isinstance(state, dict):
        raise ValueError("state.json must contain an object")
    if args.command == "set-lane":
        if "status" in patch and patch["status"] not in STATUSES:
            raise ValueError("invalid lane status")
        lanes = [item for item in state.get("lanes", []) if item.get("id") == args.lane]
        if len(lanes) != 1:
            raise ValueError("lane must match exactly one id")
        lanes[0].update(patch)
    else:
        state.update(patch)
    atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, csv.Error) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(2)
