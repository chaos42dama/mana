#!/usr/bin/env python3
"""Write run state from the single-owner locked shell."""
import argparse
import contextlib
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

STATUSES = {"planned", "running", "verifying", "verified", "reclaimed", "landed", "blocked", "failed"}
HEADER = "time\tphase\tdecision\treason\tevidence\tresult\n"


def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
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
    content = tsv.read_text(encoding="utf-8")
    if not content.startswith(HEADER) or not content.endswith("\n"):
        raise ValueError("invalid decisions.tsv header or missing final newline")
    fields = [
        datetime.datetime.now(datetime.timezone.utc).isoformat(),
        args.phase,
        args.decision,
        args.reason,
        args.evidence,
        args.result,
    ]
    row = "\t".join(
        value.replace("\t", " ").replace("\r\n", "⏎").replace("\r", "⏎").replace("\n", "⏎")
        for value in fields
    )
    atomic_write(tsv, content + row + "\n")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("mana-sync-decisions.py")), str(args.run_dir)],
        check=False,
    )
    if result.returncode != 0:
        # 行已落盘（tsv 是权威源），但投影重建失败：报非 0 并明说「勿重复 append」，
        # 避免编排者重试导致重复决策行；后续跑 mana-sync-decisions.py 补投影即可。
        raise ValueError(
            "decisions.tsv 已写入，但 decision_log 投影重建失败"
            f"（mana-sync-decisions.py rc={result.returncode}）——勿重复 append-decision，"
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
    state_path = args.run_dir / "state.json"
    if args.command == "set-run" and args.init:
        # run 初始化：持锁 shell 内第一次写盘，state.json / decisions.tsv 还不存在就建。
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
    patch = parse_object(args.json)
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
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(2)
