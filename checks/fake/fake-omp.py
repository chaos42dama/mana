#!/usr/bin/env python3
"""离线测试替身：模拟被派发的 omp 工人。

两种行为：
  1. `--help`：打印一段 flag 帮助（可用 FAKE_OMP_HELP 覆盖；用来验证
     orchestrator 的「flag 必须在运行时 --help 中出现，否则 fail closed」）。
  2. 其它：按守卫的 receipt 契约写一份 receipt（除非 FAKE_OMP_NO_RECEIPT=1），
     然后睡眠，模拟一个还活着的 pane。FAKE_OMP_FORGE 可注入各种伪造/陈旧 receipt。

它不调用任何模型、不联网、不改任何仓库。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import sys
import time

DEFAULT_HELP = """usage: omp [options] [prompt]

  --trusted-extension=<value>   load an exact extension module
  --session-dir=<value>         where sessions are written
  --max-time=<value>            wall clock budget
  --no-skills                   disable skill discovery
  --no-rules                    disable rules discovery
  --no-context-files            disable context files (AGENTS.md, CLAUDE.md, ...)
  --model=<value>               model override
"""

argv = sys.argv[1:]
if "--help" in argv:
    sys.stdout.write(os.environ.get("FAKE_OMP_HELP", DEFAULT_HELP))
    sys.exit(0)

guard = None
for index, token in enumerate(argv):
    # 编排器发的是 `--trusted-extension=<path>`（与本机 omp --help 写法一致）；空格形式也兼容。
    if token.startswith("--trusted-extension="):
        guard = token.split("=", 1)[1]
    elif token == "--trusted-extension" and index + 1 < len(argv):
        guard = argv[index + 1]

receipt_path = os.environ.get("ALMA_OMP_GUARD_RECEIPT")
forge = os.environ.get("FAKE_OMP_FORGE", "")

if receipt_path and os.environ.get("FAKE_OMP_NO_RECEIPT") != "1":
    sha = hashlib.sha256(pathlib.Path(guard).read_bytes()).hexdigest() if guard else ""
    created = datetime.datetime.now(datetime.timezone.utc)
    if "stale" in forge:
        created = created - datetime.timedelta(hours=1)
    receipt = {
        "schema": "alma-omp-guard/1",
        "guard_version": "0.1.0",
        "guard_path": guard,
        "guard_sha256": sha,
        "pid": os.getpid(),
        "lane_id": os.environ.get("ALMA_OMP_LANE_ID"),
        "run_id": os.environ.get("ALMA_OMP_RUN_ID"),
        "attempt": int(os.environ.get("ALMA_OMP_ATTEMPT", "1")),
        "cwd": os.getcwd(),
        "allow_paths": [item for item in os.environ.get("ALMA_OMP_LANE_ALLOW_PATHS", "").split(",") if item],
        "allow_bash": os.environ.get("ALMA_OMP_ALLOW_BASH") == "1",
        "allowed_tools": ["read", "grep", "glob", "ast_grep", "write", "edit", "bash", "todo"],
        "extra_read_paths": [os.environ.get("ALMA_OMP_EXTRA_READ_PATHS", "")],
        "created_at": created.isoformat(),
    }
    if "pid" in forge:
        receipt["pid"] = os.getpid() + 4242
    if "sha" in forge:
        receipt["guard_sha256"] = "0" * 64
    if "cwd" in forge:
        receipt["cwd"] = "/tmp/not-the-lane"
    if "lane" in forge:
        receipt["lane_id"] = "someone-else"
    if "schema" in forge:
        receipt["schema"] = "something-else/9"
    if "allow" in forge:
        receipt["allow_paths"] = ["/"]
    path = pathlib.Path(receipt_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    # 模拟运行时触发 session_start：守卫会把 session_start_seen 回写进 receipt。
    # FAKE_OMP_NO_SESSION_START=1 用来模拟「模块加载了但 handler 从没被调用」。
    if os.environ.get("FAKE_OMP_NO_SESSION_START") != "1":
        time.sleep(float(os.environ.get("FAKE_OMP_SESSION_START_DELAY", "0.2")))
        receipt["session_start_seen"] = True
        receipt["session_start_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        tmp = path.with_suffix(f".tmp-{os.getpid()}")
        tmp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

time.sleep(float(os.environ.get("FAKE_OMP_SLEEP", "45")))
