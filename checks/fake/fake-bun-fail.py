#!/usr/bin/env python3
"""离线测试替身：模拟「守卫自检失败」的 bun。

orchestrator 的 preflight 用 `bun <guard>` + ALMA_OMP_GUARD_SELFTEST=1 验证守卫；
这个替身直接以非零退出，用来证明 preflight 会因此 fail closed。
"""

import os
import sys

if os.environ.get("FAKE_BUN_MODE") == "silent-pass":
    # 退出码 0 但不打印 selftest OK：orchestrator 必须仍然判失败
    sys.stdout.write("ok: 假装通过\n")
    sys.exit(0)

sys.stderr.write("fake-bun: 模拟守卫自检失败\n")
sys.exit(1)
