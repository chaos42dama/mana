#!/usr/bin/env python3
"""离线测试替身：模拟 hc 的 run/get/read/send/kill/rm/ls。

仅供 checks/ 下的离线测试使用；没有 FAKE_HC_STATE 环境变量就拒绝运行（exit 97），
以免被误当成真实 hc。它不会连接任何真实 pane、不会发任何消息。

支持的环境变量：
  FAKE_HC_STATE           必填，状态目录（terminals.json / sends.jsonl / screen-*.txt）
  FAKE_OMP_BIN            run 时把 argv 里的 `omp` 换成这个可执行文件
  FAKE_HC_SEND_FAIL=1     send 直接失败
  FAKE_HC_SEND_STARTED    send 返回的 started：true（默认）/ false / null（未确认送达）
  FAKE_HC_STRIP_GUARD_ARGV=1  get/ls 报告的 argv 里抹掉守卫路径（模拟 argv 证据缺失）
  FAKE_HC_READ_INCOMPLETE=1   read 返回 complete=false（模拟全屏 app 只给屏幕）
  FAKE_HC_GET_ERROR=<kind>    get 返回非 not_found 的错误（模拟 hc core 不可用）
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import time

STATE = os.environ.get("FAKE_HC_STATE")
if not STATE:
    print("fake-hc: 需要 FAKE_HC_STATE（仅离线测试使用）", file=sys.stderr)
    sys.exit(97)

ROOT = pathlib.Path(STATE)
ROOT.mkdir(parents=True, exist_ok=True)
DB = ROOT / "terminals.json"
SENDS = ROOT / "sends.jsonl"


def load() -> dict:
    if DB.is_file():
        return json.loads(DB.read_text(encoding="utf-8"))
    return {"next_id": 1, "terminals": {}}


def save(db: dict) -> None:
    DB.write_text(json.dumps(db, ensure_ascii=False, indent=1), encoding="utf-8")


def find(db: dict, target: str):
    for address, entry in db["terminals"].items():
        if target in (address, entry.get("name")):
            return address, entry
    return None, None


def split_args(argv: list[str]):
    program: list[str] = []
    if "--" in argv:
        idx = argv.index("--")
        argv, program = argv[:idx], argv[idx + 1 :]
    opts: dict[str, list] = {}
    positionals: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--"):
            key = token[2:]
            value = None
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                value = argv[i + 1]
                i += 1
            opts.setdefault(key, []).append(value)
        else:
            positionals.append(token)
        i += 1
    return opts, positionals, program


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def reported_argv(entry: dict) -> list[str]:
    argv = list(entry.get("argv") or [])
    if os.environ.get("FAKE_HC_STRIP_GUARD_ARGV") == "1":
        argv = ["<redacted>" if item.endswith("alma-omp-guard.ts") else item for item in argv]
    return argv


def view(entry: dict) -> dict:
    out = dict(entry)
    # 真实 hc 的 Terminal.argv 与 foreground.argv 都带完整命令行：两处都要抹，
    # 否则「argv 证据缺失」只抹一处，orchestrator 还能从另一处捡回守卫路径（与真实行为不符）。
    out["argv"] = reported_argv(entry)
    if alive(entry.get("pid")):
        out["foreground"] = {
            "pid": entry["pid"],
            "name": "python3",
            "argv": reported_argv(entry),
            "cwd": entry.get("cwd"),
        }
    else:
        out["state"] = "finished"
        out["foreground"] = None
    return out


def main(argv: list[str]) -> int:
    opts, positionals, program = split_args(argv)
    if not positionals:
        print("fake-hc: 缺少动词", file=sys.stderr)
        return 2
    verb = positionals[0]
    db = load()

    # 模拟 hc core 不可用：必须在 not_found 判定之前生效，否则回收流程永远看不到「不可判定」。
    if verb == "get" and os.environ.get("FAKE_HC_GET_ERROR"):
        print(json.dumps({"error": {"kind": os.environ["FAKE_HC_GET_ERROR"], "message": "injected"}}), file=sys.stderr)
        return 1

    if verb == "run":
        name = (opts.get("name") or [None])[0]
        cwd = (opts.get("cwd") or [None])[0]
        labels = {}
        for item in opts.get("label", []):
            if item and "=" in item:
                key, value = item.split("=", 1)
                labels[key] = value
        env_extra: dict[str, str] = {}
        argv_program = list(program)
        if argv_program and argv_program[0] == "env":
            argv_program = argv_program[1:]
            while argv_program and "=" in argv_program[0] and not argv_program[0].startswith("-"):
                key, value = argv_program[0].split("=", 1)
                env_extra[key] = value
                argv_program = argv_program[1:]
        if argv_program and os.path.basename(argv_program[0]) == "omp":
            fake = os.environ.get("FAKE_OMP_BIN")
            if not fake:
                print("fake-hc: 需要 FAKE_OMP_BIN", file=sys.stderr)
                return 97
            argv_program = [fake, *argv_program[1:]]
        proc = subprocess.Popen(
            argv_program,
            cwd=cwd,
            env={**os.environ, **env_extra},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        address = f"t{db['next_id']}"
        db["next_id"] += 1
        db["terminals"][address] = {
            "address": address,
            "name": name,
            "argv": program,
            "cwd": cwd,
            "labels": labels,
            "state": "live",
            "pid": proc.pid,
            "turn": 0,
            "status": None,
            "title": name or address,
            "created_ms": int(time.time() * 1000),
            "screen": "",
        }
        save(db)
        print(json.dumps(view(db["terminals"][address]), ensure_ascii=False))
        return 0

    if verb in {"get", "read", "send", "kill", "rm"}:
        if len(positionals) < 2:
            print(f"fake-hc: {verb} 缺少目标", file=sys.stderr)
            return 2
        target = positionals[1]
        address, entry = find(db, target)
        if entry is None:
            print(json.dumps({"error": {"kind": "not_found", "message": target}}), file=sys.stderr)
            return 1

        if verb == "get":
            injected = os.environ.get("FAKE_HC_GET_ERROR")
            if injected:
                print(json.dumps({"error": {"kind": injected, "message": "injected"}}), file=sys.stderr)
                return 1
            print(json.dumps(view(entry), ensure_ascii=False))
            return 0

        if verb == "read":
            name = entry.get("name") or address
            for candidate in (ROOT / f"screen-{name}.txt", ROOT / "screen.txt"):
                if candidate.is_file():
                    text = candidate.read_text(encoding="utf-8")
                    break
            else:
                text = ""
            complete = os.environ.get("FAKE_HC_READ_INCOMPLETE") != "1"
            print(
                json.dumps(
                    {
                        "text": text,
                        "complete": complete,
                        "how": "fake" if complete else "screen",
                        "why": None if complete else "working",
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        if verb == "send":
            if os.environ.get("FAKE_HC_SEND_FAIL") == "1":
                print("fake-hc: send 失败（测试注入）", file=sys.stderr)
                return 1
            text = positionals[2] if len(positionals) > 2 else ""
            record = {
                "target": target,
                "text": text,
                "force": "--force" in argv,
                "ts": time.time(),
            }
            with SENDS.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            entry["turn"] = int(entry.get("turn", 0)) + 1
            save(db)
            started_raw = os.environ.get("FAKE_HC_SEND_STARTED", "true").lower()
            started = {"true": True, "false": False, "null": None}[started_raw]
            print(json.dumps({"turn": entry["turn"], "started": started, "status": None, "wait": None}))
            return 0

        if verb == "kill":
            pid = entry.get("pid")
            if alive(pid):
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(os.getpgid(pid), sig)
                    except (ProcessLookupError, PermissionError):
                        try:
                            os.kill(pid, sig)
                        except (ProcessLookupError, PermissionError):
                            pass
                    deadline = time.time() + 2
                    while time.time() < deadline and alive(pid):
                        time.sleep(0.05)
                    if not alive(pid):
                        break
            entry["state"] = "finished"
            save(db)
            print(json.dumps(view(entry), ensure_ascii=False))
            return 0

        if verb == "rm":
            if alive(entry.get("pid")):
                print("fake-hc: pane 仍存活，拒绝 rm", file=sys.stderr)
                return 1
            del db["terminals"][address]
            save(db)
            print(json.dumps({"removed": address}))
            return 0

    if verb == "ls":
        wanted = {}
        for item in opts.get("label", []):
            if item and "=" in item:
                key, value = item.split("=", 1)
                wanted[key] = value
        terminals = []
        for entry in db["terminals"].values():
            labels = entry.get("labels") or {}
            if all(labels.get(key) == value for key, value in wanted.items()):
                terminals.append(view(entry))
        print(json.dumps({"terminals": terminals}, ensure_ascii=False))
        return 0

    print(f"fake-hc: 不支持的动词 {verb}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
