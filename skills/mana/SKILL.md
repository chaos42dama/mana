---
name: mana
description: "OMP orchestrator + Herdr Pi 工人的自主工程流程（/mana）。支持 intake、上下文重建（how/why/teach/recall/echo/anti）、只读设计（architect）与只读原型（prototype），以及授权后的 Pi lane 自主执行、验收、PR、CI、merge、清理。Triggers: /mana, mana, 自主编排, Pi subagent, 自主 landing, /mana how, /mana why, /mana teach, /mana recall, /mana echo, /mana anti, /mana architect, /mana prototype, /mana veri。"
---

# /mana — OMP 自主编排

`/mana` 有四个互斥入口：**context** 只读（上下文重建 + architect 只读设计 + prototype 只读原型）；**intake** 把模糊目标收敛为可验收的 Issue；**run** 只在负责人（下称 CTO）对该 Issue 明确授权后，由当前 OMP session 作为 orchestrator，调度 Herdr 专属 pane 内的 **Pi** 工人完成 dispatch → supervise → verify → land → reclaim；**resume <run-id>** 先只读对账、再按「run 单 owner 执行入口」接管锁恢复既有 run 的监督，不重新 intake 或启动新 run。

> 本技能假定运行环境为 **OMP（oh-my-pi）+ Pi 编码 agent + herdr**，不兼容其它 agent 宿主。

## §0 不变量（违反即停）

全局 skill 目录：`~/.omp/agent/skills/mana/`；全局脚本目录：`~/.omp/agent/skills/mana/scripts/`。`bash scripts/mana-install.sh` 同步两份安装产物：仓内布局镜像至 `~/.omp/agent/skills/mana/skills/mana/`、`scripts/`、`checks/` 等原相对路径；技能加载所需 `SKILL.md` 与 `references/` 另落全局 skill 根。仓内命令引用全局脚本绝对路径。

1. **state 是唯一事实源**。状态存 `<repo>/.mana/<run-id>/state.json`（`.git/info/exclude` 排除 `.mana/`）。每次监督 sweep 先重读，再原子重写。会话记忆不可信。
2. **DONE 是 claim 不是 verdict**。工人报完成后，orchestrator 必须亲自重跑该 lane 的验收命令，通过才信。
3. **代码 lane 必须 worktree 隔离并由 Pi 执行**。用 `herdr worktree create` 创建本 run 工作区，在其专属 pane 执行 `herdr agent start <name> --kind pi`（pi 线路专用；pig 为可选工人线路，启动见 §2 pig 分支）；不得用 OMP `task`/`workpool` 充当代码工人。只读 lane 同样优先 Pi pane；只有一次性无会话调查才可用 OMP `scout`。
4. **lane 永不 push/merge**。发布权只在 orchestrator，工人永不 push/merge。orchestrator 对远端的 push 仅限两类，且都只针对本 run 创建的分支：§4.1 的 verified 快照推送（每条 code lane 转 `verified` 后推一次 run 分支快照）与 landing push——两类都只追加新 commit，**禁止 force-push**，禁止推 main 或非本 run 的分支。
5. **永不 force-push、永不碰非本 run 创建的分支/worktree/会话**。
6. **一次授权覆盖已批准的 run，tier 由机器判定**（前置：当前仓库已满足「仓库前置条件」节，否则只走 context/intake）。state 写入 `authorization: {issue, approved_at, scope, autonomous_landing: true|false, tier_grants: [{patterns: [路径 glob], max_tier, guard, approved_at}]}`。
   - **`autonomous_landing` 默认 `true`**：CTO 一句 `/mana run #<issue>` 即为逐 run 授权（含“自主 PR→CI→merge→清理”），不再需要长参数。需要保留人工 merge 门时才显式 `/mana run #<issue> --manual-landing`（state 写 `false`）。
   - 默认 true 只免掉「逐次问是否自主落地」这一层，**不改变 tier 判定**：仍须被某条 `tier_grants` 完全覆盖且守卫 `exit 0` 才 landing；未覆盖的 tier B 照旧在 §1.4 预检停。
   - `autonomous_landing=true` 时 tier 不靠人肉判断：变更集被某条 `tier_grants` 完全覆盖、且该条 `guard` 命令 `exit 0` → 该 lane 记 tier A，直接 landing，不再问 CTO。
   - 无 `tier_grants` 覆盖的 tier B 需求在 §1.4 预检就停，不派发；禁止“跑完再问”。
   - pattern 以 `/` 结尾表示授权整棵子树。toml 授权必须同时给 `--allow-key` 键前缀，否则只授权了路径、没授权内容。
   - 共享只读资源（如目标仓的 `res/`）、密钥、认证、支付、非本 run 的资源、main/DBA 强推或删除，始终不在授权范围，任何 `tier_grants` 都不得覆盖。
   - 默认守卫 `~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py`（由正本安装器分发，无需复制到目标仓）：`--self-test` 自检；`--paths a,b` 预测模式（只比路径）；`--base origin/main --allow-key ui.txt.` 复核模式（路径 + 键范围）。
   - **常备授权块**：CTO 批准并合入 main 的长周期授权块可直接写进 SKILL.md 或 Issue；run 启动时并入 `state.authorization.tier_grants`，命中即按本条判 tier A，不再逐 Issue 询问。
7. **工人永不因交互 UI 停机**。工人 lane 必须带 `MANA_WORKER=1` 启动（§2 dispatch 的 `--env`）。该模式下三处宿主扩展（本仓库 `extensions/pi/`）同时转入工人语义，各自带内联自检：
   - `mana-worker.ts`：交互式提问类工具（`ask_question`/`question`/`ask`…）在 `tool_call` 阶段直接 block，并把「按 `recommended`/(Recommended) 项自决、把结论写进交付『决策』段」的指令回灌给模型；会话启动 notify 一次，orchestrator 可由 pane 输出确认 env 已生效。同扩展还承担进程内确定性反射断路器（监听 `tool_result`：连续 3 次工具报错自动注入 `REFLEX_PROMPT_INJECTION` 反射提示，连续 6 次报错触发 `stalled_loop` 断路器阻断盲目重试；`MANA_LANE_ALLOW_PATHS` 非空时在 `write`/`edit` 阶段事前拦截越界写入）与会话 JSONL 旁路蒸馏（`lanes/<lane-id>.events.jsonl`）。自检 `PI_MANA_WORKER_SELFTEST=1 bun extensions/pi/mana-worker.ts`。
   - `safe-guard.ts`：危险 bash 只 `notify` 告警，不弹确认；受保护路径硬 `block`；`.pi/` 命中但落在工作区内（worktree 里的仓库文件，如 `.pi/skills/**`）不算受保护路径，只有工作区外的用户级 `~/.pi/**` 才拦。自检 `PI_SAFE_GUARD_SELFTEST=1 bun extensions/pi/safe-guard.ts`。
   - `precommit-review.ts`：整门关闭，不武装、不拦截、不排队 `/review`。原因：pi-review 的 `/review` 在非空会话里 `ctx.ui.select("Start review in:", ["Empty branch","Current session"])`，收尾还要人工 `/end-review`，工人 pane 没有人类 → 死锁；历史 run 里多个 lane 曾各自临场改用 `PI_SKIP_REVIEW=1` 绕过。审查职责改由 orchestrator 复验与 PR 评审承担。自检 `PI_PRECOMMIT_SELFTEST=1 bun extensions/pi/precommit-review.ts`。
   - `mana-worker-compact.ts`（工人侧 compaction 接管）：`MANA_WORKER=1` 下接管 `session_before_compact`，把工人协议块 + 原始 brief + 上次摘要整段写进压缩结果，压缩后工人不丢交付契约。自检 `PI_MANA_WORKER_COMPACT_SELFTEST=1 bun extensions/pi/mana-worker-compact.ts`；**run 预检必须一并跑**。
   - `mana-compact.ts`（编排者侧 compaction 注入，OMP `extensions/`）：`session.compacting` 时把 §0 不变量 + 当前 run 的 lane 快照 + 下一步注入压缩摘要，压缩后 orchestrator 不丢 state 对账能力；无 `.mana/` 时不干预。自检 `MANA_COMPACT_SELFTEST=1 bun extensions/mana-compact.ts`；**run 预检必须一并跑**。
   - 以上扩展自检与 run 预检（环境/pi 解析/线路/装机/配置）已脚本化为 `~/.omp/agent/skills/mana/scripts/mana-preflight.sh`，run 启动先实跑一遍，全过才派发。
   - 因此 lane 内的 VCS 变更、提交和本地 branch 清理应直接执行；不得把 Herdr `blocked` 当常规控制流。**run 中若仍出现确认 UI，视为配置漂移**：orchestrator 先 `get/read` 查因（首要检查 pane 内 `printenv MANA_WORKER` 是否为 `1`），记录原文并在 state 记 `blocker`；只有当屏幕命令、目标和影响完全匹配 state 中已批准 lane 的本地 worktree 操作时才 `herdr agent send-keys <name> enter`。远端删除、push/merge、共享只读资源、密钥、认证、支付、main/DBA 重写一律 `blocked`。不得盲发 `enter`；宿主强制阻止的确认不是可绕过的授权门，必须记录其原文并上报。
8. **Pi worker 必须回收**。lane 验收后，orchestrator 关闭它创建的专属 tab：`herdr tab close <tab-id>`；随后 `herdr agent get <name>` 和 `herdr pane get <pane-id>` 必须均为 `not_found`，且 `herdr tab get <tab-id>` 必须为 `not_found`。未回收不得报告 run 完成。
9. **orchestrator 自身同样不得停在选择上**。自主 run 内：不调用 `ask`；需要决策时按同一条规则自决（有 `recommended` 取之，否则取自评最优首项），并把结论写进 `state.decision_log`；宿主兜底是 `~/.omp/agent/config.yml` 的 `ask: {timeout: 30}`（超时自动选中 recommended，无则首项；plan mode 下不生效）。只有 tier 判定/授权边界/§0.6 红线才上报 CTO，且一个 run 最多汇总问一次。

10. **告警先归门禁，不在门禁内的诊断不构成必改项**。宿主工具（pi-lens 的 shellcheck/LSP、IDE 波浪线、任何 advisory 输出）会报出**不属于本仓门禁**的 error，工人按它「修」就是修一个不存在的问题。判读顺序固定：① 先确认该告警落在哪条门禁里 —— `make -C <dir> lint` / CI job / Issue 正文声明的检查命令；② 落在门禁内才修，且以**门禁命令的实际退出码**为判据，不以工具面板的红点为准；③ 不落在任何门禁内 → 不修，记进交付「决策」段一句「`<工具>` 对 `<文件>` 报 `<code>`，不属任何门禁，未处理」。
   - 实证（nrc run `nrc-9-live`）：pi-lens 把 `Makefile` 归为 shell 文件并派 shellcheck，报 `2 blocking, 12 warning`；而该仓 `make lint` 只检查 `*.sh`（`for f in *.sh`），**从不检查 Makefile**，实测一直 `clean`。工人被这 2 条 blocking 驱动，反复"修"不存在的错误，**70+ 分钟零提交**。根因与跨工具通用修法见 mana #124。
   - 编排者侧对应动作：dispatch brief 必须写清「本轮真门禁是哪些命令」（§2 brief 三段式的 `instructions` 要求），使工人有据可依，而不是把所有面板告警当必改项。

### run 单 owner 执行入口

- 任何 run 的 state 写入、Issue 修改、Herdr mutation、push/PR/merge/reclaim 前，orchestrator 必须先启动持锁执行会话。锁覆盖整个 run，不是逐条命令加锁。read-only recall/context 不需要锁。**唯一例外**：创建用于承载持锁 shell 的 `run:<run-id>:lock` tab，以及按 §4 审计 CLEAN 后关闭并核验该 lock tab（此时锁 shell 已退出）。
- **持锁 shell 住在本 run 专属 tab，不住人类 tab**：**顺序固定为 ① 建 tab → ② 暂存 id → ③ 起持锁 shell → ④ 确认持锁 → ⑤ 持锁 shell 内初始化 state 并写入 id**，不得颠倒（先持锁后写 state 是硬序：state 写入必须在锁内）。
  - ① `herdr tab create --label run:<run-id>:lock --cwd <repo> --no-focus` 开一个独立 tab（人类 tab 不被 split，编排者 pane 保持全尺寸可人工介入）。
  - ② 从返回的 `.result.tab.tab_id` 与 `.result.root_pane.pane_id` 取得 id（**`tab create` 返回 `.result.tab` 与 `.result.root_pane`**），**暂存在编排者会话里**（暂存 ≠ 写 state；此时 state 还未初始化）。
  - ③ 在该 tab 的 root pane 里起持锁 shell（命令见下条），④ 确认持锁成立（锁被占时入口返回 73 ⇒ 停，不得继续）。
  - ⑤ **在持锁 shell 内**：新 run 用 `mana-state.py set-run <RUN_DIR> --init --json '<merge-object>'` 初始化 `state.json`，把 ② 的 id 写进 `orchestrator_tab_id`/`orchestrator_pane_id`；首次 `append-decision` 前须在锁内写入非空 `lanes`，否则不得追加。resume 先重读既有 state，再用不带 `--init` 的 `set-run` 更新这两个 id，缺失 state 时停，不重建。
  - 持锁 shell 的生命周期覆盖整个 run；run 收尾时按固定顺序：先把 `exit` 发进持锁 shell 并等其退出，再在锁定 shell **之外**跑 `mana-run-audit.py`，再 `herdr tab close <orchestrator_tab_id>`，最后 `herdr tab get <orchestrator_tab_id>` 必须 `not_found`（herdr **不随进程退出自动关 pane/tab**，不显式关就会残留）。**审计在持锁 shell 退出后执行**；审计结果必须为 `CLEAN`（`flock: FREE`、`holder: none`）才可关闭 lock tab。若判 `DIRTY`/`HELD`，不得关闭 lock tab，按 §4 核实并处理持锁进程后重跑审计。崩溃遗留的 `run:<run-id>:*` tab **不自动清理**，由 `/mana resume` 对账时列出、人工关闭（避免误关非本 run 的 tab）；接管方另建自己的 lock tab（同 label 不同 `tab_id`，按 id 区分）。
- `RUN_DIR` 必须是 **canonical 主仓路径** `<主仓>/.mana/<run-id>`，所有会话与 worktree 共用该目录；禁止在各 worktree 下另建同名 run 分裂锁。新 run 只允许先创建这个目录，随后先取锁再初始化 state；旧 run 必须使用既有目录。入口要求目录存在，并以 `Path.resolve(strict=True)` 规范化路径。
- 启动下列持久 shell，让整个 run 的后续命令都发往这一个 shell（主仓与 run 路径替换为实际绝对路径，OWNER 使用可读会话标识）：

  ```sh
  python3 ~/.omp/agent/skills/mana/scripts/mana-run-lock.py <repo>/.mana/<run-id> <session-id> -- /bin/bash --noprofile --norc
  ```

  （`<repo>` = 当前主仓绝对路径；锁脚本由全局安装器分发，见「全局装机前置与仓库前置条件」。）

  后续必须发送到这一个 shell；state 的读取、RMW 和原子替换，以及所有上述 mutation 命令均在此执行。不得另开 `bash`、直接用 `write/edit` 工具或另一个会话绕过。启动失败不得继续发送 mutation；保持该 shell 活到 run 全部操作完成。
- 固定锁文件是 `RUN_DIR/orchestrator.lock`；`fcntl.flock(LOCK_EX|LOCK_NB)` 竞争失败返回 **73**，不会执行子命令。第二会话只能只读或等待显式接管：原 owner 停止 mutation、退出执行会话，确认后代结束，再由新 owner 成功取锁并重读 state。**严禁删除、替换 lock 文件来解决冲突**，否则 inode 分裂会产生双 owner。
- 入口在同一进程 `os.execvpe`，显式设置锁 FD 可继承；shell `exec` 保留锁，无额外 wrapper。正常退出、信号或异常结束时，最后一个持有该 FD 的进程结束才释放锁；exec 失败自动关闭 FD，命令不存在返回 127，其余 exec 错误返回 126。命令退出码原样保留。
- fork 后代会继承锁：后台 child 仍持 FD 时，父进程死亡也不能提前接管。持锁 shell 不得提前关闭 FD；命令若主动关闭未知 FD（例如 `close_fds`）则不能代替原 shell 承担锁生命周期。避免脱离会话的后台 mutation，退出前等待后代完成；不能仅凭 PID 消失或元信息判断可接管。
- **禁止 `mkfifo` + 管道喂命令建持锁会话**（run #3 实测事故）。持锁会话只能是 herdr pane 的真 tty；`nohup bash -c '…read…' < fifo` 这类写法有两个连环缺陷：① 读端**继承了写端 fd** 时 `read` 不返回 EOF（写端由自身 `exec 7<>` 持有即成立），进程永久阻塞且不占 CPU，常规巡检发现不了；② 它握的正是 `orchestrator.lock`，于是任何 `resume` 取锁都拿到 73。管道喂命令同理：写完一端关闭只是"有时"EOF，取决于谁还留着写端，不可判定。
- 持锁进程**不能靠脚本名或 cmdline 找**：`mana-run-lock.py` 用 `os.execvpe` 落地成目标命令，进程名里**没有** `mana-run-lock`，`pgrep -af 'mana-run-lock'` 对这类孤儿是**假阴性**。唯一可靠取证是按锁文件 `(st_dev, st_ino)` 扫 `/proc/<pid>/fd`。
- `flock` 仅提供合作进程互斥，不是同 UID 安全沙箱，不能阻止直接工具写入。锁文件中的 owner/PID/run_dir 仅用于诊断，不是权限依据，也不是状态库。
- 历史 state/Issue 的修正由 Main 负责：保留原始 `observed_claim`，追加 `correction` 和 `source` 证据；不得把旧 claim 静默改成已验证事实。本入口只实现单 owner 锁，不修历史数据。

### 全局装机前置与仓库前置条件

全局技能 ≠ 全局可 run。先由正本仓运行 `bash scripts/mana-install.sh`；完整指令集按仓内相对路径镜像，并将 `SKILL.md` 与 `references/` 另落 `~/.omp/agent/skills/mana/` 技能根；两个必需脚本须已装入 `~/.omp/agent/skills/mana/scripts/`。预检源变量：`MANA_SRC` 指定扩展正本源，缺省解析顺序为显式 `MANA_SRC` → 当前仓 `git-common-dir` 候选 → 全局镜像目录；镜像同时含 `extensions/` 与 `checks/` 时，镜像目录就是默认源，无需设置 `MANA_SRC`，会跑全装机门与 `mana-selftest.sh --quick`。镜像不完整时保留可见 `WARN` 并降级为已安装扩展自检。`MANA_REPO` 指定 run-state 所属目标仓，缺省为当前工作目录的 git 根。再逐仓核对其余前置，缺项只走 context/intake：

1. `~/.omp/agent/skills/mana/scripts/mana-run-lock.py`：run 单 owner 持锁入口；`python3 ~/.omp/agent/skills/mana/scripts/test_mana_run_lock.py` 自检。
2. `~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py`：tier 守卫；`python3 ~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py --self-test` 须通过。
3. `.git/info/exclude` 含 `.mana/`；`.gitignore` 未跟踪 run 产物。
4. 该仓 AGENTS.md 明确：受保护分支、只读上游区、`tier_grants` 红线的仓内定义。
5. CTO 针对该仓的 `tier_grants` 批准（常备块按仓分节维护）。
6. 工具链就绪：`herdr`、forge CLI 认证、CI 通道、`MANA_AUTONOMOUS=1`、工人侧三处扩展自检绿（§0.7）。

### tier_grants 示例

`tier_grants` 是机器可判定的授权谓词。每个块 = 路径 glob 列表 + 可选 toml 键前缀 + 守卫命令；守卫 `exit 0` 即判 tier A，可自主 landing。

```json
[
  {
    "scope": "前端文案配置化",
    "patterns": [
      "apps/web/",
      "ops/config/copy.*.toml"
    ],
    "max_tier": "A",
    "guard": "python3 ~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py --base origin/main --allow-path apps/web/ --allow-path 'ops/config/copy.*.toml' --allow-key ui.txt.",
    "approved_at": "2026-09-16"
  }
]
```

- 只授权键前缀内的改动（如 `ui.txt.`）：开关/门禁键（如 `ui.access.*`）仍判 tier B，需 CTO 另批。
- 撤销：CTO 明确指示，或删除本块即失效。

### intake（目标尚未成为可执行 Issue）

1. `/mana <目标>` 先像 `ask` 一样追问**目标、非目标、验收、风险路径、需决策项**；不派发、不写业务代码。任务精炼（sharpen）：加深深度而非膨胀边界；凡可通过实验或原型裁定的技术分歧，优先走 `/mana prototype` 取证，不可通过实验裁定的主观或产品偏好留给 CTO 拍板。
2. 把结论写成/更新 Issue（forge CLI：`gh`/`fj`/`glab` 任一，本文以 `gh` 示例）：每个 lane 有目标、文件边界、可执行 acceptance、tier、合并后清理；并**给出建议的 `tier_grants` 块**（pattern 列表 + `--allow-key` + guard 命令），供 CTO 一次批准。列出唯一启动口令：`/mana run #<issue>`（默认即自主 landing；仅当要保留人工 merge 门才加 `--manual-landing`）。
   Issue 定稿后、进入 run 之前，先跑骨架校验：`python3 ~/.omp/agent/skills/mana/scripts/check-mana-issue.py --body <file>`（或 `--number <N>` 经 forge CLI 取正文）——`exit 0` 才可授权；非 0 则回 intake 补齐缺项，不得带着缺项进 run。多 lane 并行 Issue（正文声明 ≥2 个 `lane-<id>` 或显式传 `--multi-lane`）还须包含 `Shared contracts`（跨 lane 共享 API/数据契约）与 `Ownership`（`lane -> 路径所有权矩阵`，禁止同一路径双写），契约未批不得进入 `/mana run`。护栏与验收声明必须留**可复现执行证据**，固定三段式：`Verify` 段每条 `unit`/`live` 子项写「命令：<可执行命令>」与「期望：<输出/退出码>」，`Review gate` 段写「实际：<输出摘要>」并绑定 `head_sha`——实际输出只能在实现后产生，intake 时以 Review gate 的落地要求代替。命令本身另过**静态可执行性门**：引用的仓库路径必须现在存在，或在 `Files` 段声明为本变更新增；紧跟脚本的 flag 必须被该脚本支持或在 `Files` 段声明为新增；路径不得含未替换占位符；危险命令（删根/家目录/受保护配置、强推、硬重置、sudo、dd、管道执行等）静态拒绝。该门只读文本，不执行任何命令。纯文字声明不构成证据——#145/#152 消融实测：六项规格文本（负责人/流程/样例/护栏/成果/版本）加入或移除均不改变任何检查结论，只有翻译成可执行断言才产生确定性。
3. CTO 确认 Issue 和启动口令后，才进入 run。OMP goal runtime 只是便利层（暴露 goal tool 时才 arm），**不是权威续航，也不取代 intake 的需求澄清**：intake 阶段不得把 goal runtime 当作需求澄清或续航的依赖——`state.json` + `~/.omp/agent/skills/mana/scripts/mana-heartbeat.sh` 心跳才是唯一权威续航（与 §1 run 第 2 步同口径）。

#### 设计审查四红旗（intake 阶段筛设计）

筛选视角：**假定下一个贡献者是 agent**——它只看得见自己打开的文件、照抄最近的例子、走能编译的最短路径。所以一个改动若只从单个文件看是对的、对全仓却不对，就是设计缺陷。在 intake 阶段挡掉这种缺陷，比在 review 阶段靠人逐个发现便宜。

| 红旗 | 定义 | 何时用 |
| --- | --- | --- |
| **split ownership** | 一份状态有两个写者（同一份文件/表/配置被两处代码各自修改） | 两个模块都要写同一份数据时：先定单一写者，另一处只读或走接口；定不下来就拆状态，别共享 |
| **two ways to do one task** | 同一件事有两条路（两个函数/脚本/命令做同一件事） | 发现第二份实现或第二套用法时：删旧留新或合并成一个；加路径前先问「旧的能不能改」 |
| **importable internals** | 内部实现可被外部 import/引用（没有 seam 的模块，内部符号暴露成公共入口） | 新模块被边界外 import，或内部函数被当公共 API 用时：收窄导出面，只留一个入口 |
| **hand-synced list** | 手工同步的清单（同一份内容多处各维护一份，靠人记得同步） | 看到「复制到另一处」「两处要保持一致」「记得同步」时：改成单一事实源 + 脚本/生成器同步，别靠人记 |

本仓只提供**视角**；自动化的多线路设计审查已落地为 `/mana architect`（多线路 sketch + 交叉评审，见 context 第 7 条），**Issue #13** 保留为该设计半边其余条目的总跟踪。
本仓已有该视角的实证：装机同步曾是典型 hand-synced list（`~/.omp/agent/skills/mana/SKILL.md` 曾落后正本 165 行）——`scripts/mana-install.sh` 即消除它、把用户级目录变成仓库正本安装产物的手段；`~/.omp/agent/skills/mana/scripts/mana-preflight.sh` 装机门同样用 `cmp -s` 对正本而不是再维护一份文件清单。

### context（不写业务代码；仅第 1/2/7/8/9 条 how/why/architect/prototype/veri 可开只读 lane）

`/mana how <范围>`、`/mana why <范围>`、`/mana teach <范围>`、`/mana recall <主题>`、`/mana echo <关键问题 或 #N>`、`/mana anti <关键问题 或 #N>` 是高频上下文问答的最小等价入口，不另造多套项目技能。

1. **how**：`/mana how <范围>` 以代码、运行命令、LSP 或 codebase-memory 为证据，说明当前架构、运行数据流、文件归属与边界；不把推测写成事实。**复杂度分流**：范围含糊先说出自己的理解再查（用户可纠正）。**Simple**（单模块、小工具、窄问题如「函数 X 怎么工作」）→ **不派 lane**，一条只读 explainer 单程走完；**Complex**（跨多文件/多服务、cross-cutting、全局架构概览）→ 拆成 `min(2, max_parallel_lanes)` 个**互不重叠的切面**（同时 running 的 explorer ≤`max_parallel_lanes`，默认 2；预算为 1 时单条 explorer 走完 Complex），每条一个**只读 Pi explorer lane**（dispatch 同 §2，**不传 `--model`**）。brief 要求 explorer **只取证不写散文**：找入口 → 追调用链 → 追数据流与归属边界；不要猜名字，要读代码；朝外产出是证据集合，面向人的解释留给合成环节。**合成**：把各 explorer 的发现合成一份 senior onboarding 级心智模型——数据怎么流、归属与边界在哪、哪些是推测；**推测必须显式标成推测**。lane 用完按 §0.8 回收并双 `not_found` 验证；不 push/merge/改 Issue；结论默认只在回复里给（结论 + 关键证据 + 来源），只有用户明确要存档时才写 `.mana/<context-id>/`。
2. **why**：`/mana why <范围>` 用**谨慎的调查者**姿态回答「这段代码为什么长成这样」。代码不携带动机——动机在 commit、PR、Issue、文档、对话里，不完整、有偏、常常缺失；装作读到了，就只会产出误导人的自信猜测。**代码锚点先行**：派 investigator 前必须拿到文件路径与行区间、关键符号、初始 commit 列表、从 merge commit 里抽出的 PR 号（`git blame -L <start>,<end> <file>`、`git log --follow -p -- <file>`、`git log --oneline -20 -- <file>`、`git log -1 --format=%B <commit>` 抽 `(#1234)`、`gh pr view <n> --json title,body,author,createdAt,mergedAt,labels,closingIssuesReferences,comments,reviews`）；**没有锚点不派 lane**。**并行取证**：按**本机实际可用**的证据类别派 lane（source control = `git` + `gh`；issue tracker = `gh issue` / `gh pr`；long-form docs = 仓库内文档与 session 记忆；`codebase-memory` MCP 可用则单列一类）。**每个类别一条 lane，各管一个来源，不要让一条 lane cover 多个来源**，brief 内联调查原则；同时 running 的 investigator ≤ `max_parallel_lanes`（state 顶层预算，默认 2，与 code lane 同一预算），类别多于预算就回收一条再派一条；类别为空/查无证据要**写进缺口清单**（Document the null），不得跳过搜索。**合成**：由一条只读 synthesizer lane（回收完 investigator 后启动），内联认知分级原则，按其四档输出——`direct`（有人**白纸黑字**写过为什么，如 PR 正文写「修的是用户有 >1000 条时无法分页」）、`supported`（有指向性证据但没直说）、`inference`（推断，必须写出推断链）、`unknown`（查不到，明确说查不到，含查证范围）；**每条结论要么带出处、要么带标签**，把 inference 写成 direct 属违规。lane 同样按 §0.8 回收并双 `not_found` 验证；**不传 `--model`**、不 push/merge/改 Issue；结论默认只在回复里给（结论 + 关键证据 + 来源），只有用户明确要存档时才写 `.mana/<context-id>/`。
3. **teach**：复用 how 和 why 的证据，以中文分层解释“它是什么、怎样运作、为什么这样取舍”；涉及三项以上参与者时用递进图，不改代码。
4. **recall**：默认回看本仓最近七天的会话记忆、`.mana/*/state.json`、Issue/PR、分支和 worktree 现状，产出至多五条的当前状态、未决问题和唯一下一步；用户给出完整状态时不重复挖掘。
5. **echo**：目标对齐自检——检验的是**对当前任务目标的理解**是否偏移，不是项目状态（那是 recall）。只读：不写代码、不派 lane、不改 Issue、不碰 state。步骤：① 用自己的话重述「我认为你的目标是什么、我试图解决的问题是什么」；② 给 `#N` 时先读该 Issue 全文与已有评论，输出「Issue 原文目标 vs 我当前理解」的 diff 并标出偏移；③ 不清楚处**立即反问并停在这里，不落笔**；④ 末尾列出需要 CTO 拍板的分歧点清单。发现偏移只报告、不自行纠正，要改转 intake。回复优先评论到对应 Issue，只给结论 + 关键证据 + 方案。
6. **anti**：`/mana anti [<主题|#N>]` 是只读**前提审计**入口——追问任务定义本身是否问错了、反复讨论里一直绕着走却没问出口的是什么。分工：echo 检「我对目标的理解有无偏移」，anti 检「那个目标本身是否该重写」；intake 收敛已确认目标，why 查代码动机，recall 报近况。只读：不写代码、不派 lane（默认，不实现 `--deep`）、不改 Issue、不碰 state；发现误区只报告、不自行纠正。给 `#N` 时先读 Issue 全文与关键评论，无 `#N` 时用当前会话与用户给的主题。七步：① 复述表层问题集（2–5 条，带来源）；② 标绕行信号（换方案不换问题 / 加约束回避冲突 / 重复同构 intake），无证据写 `unknown`；③ 显式回答种子句，若有更深未问问题**只提 1 个**主候选（可附 ≤2 个次选并标明），若无明写「未发现更深未问问题」并说明查证范围；④ 标误区类型 `wrong-goal`/`proxy-metric`/`scope-smuggling`/`premature-solution`/`avoided-constraint`/`identity-leak`（可组合）；⑤ 主候选成立时给三行重定义草案（原问题 / 更深问题 / 重开后的非目标·验收·风险）；⑥ 停问清单 ≤3 个必须 CTO 拍板的问题，不清楚立即停，不落实现计划、不派 lane；⑦ 出口建议三选一（保持原定义转 echo/intake | 按草案转 intake 重写 #N | 先 `/mana why`/`how` 取证）。固定输出头与种子句见 `~/.omp/agent/skills/mana/references/anti-premise-prompt.md`。
7. **architect**：`/mana architect <范围>` 是只读设计入口——开多条独立只读 Pi lane 出结构互异的整体 sketch，交叉评审后合成一份 design package。五阶段：
   - **A 接地**：以 `/mana how` 的证据为准；「命名了一个文件」不算接地，必须给出追踪过的模型（数据流、归属、边界）。设计若改动既有归属或分层，再用 `/mana why` 取 rationale 并当作约束。纯 greenfield 且无周边系统要集成时可跳过 A，但要在产物里写明跳过理由。
   - **B 独立 sketch**：开 **2–3 条只读 Pi lane**（每条独立 tab + 独立上下文 + `--env MANA_WORKER=1`）：`herdr tab create --label run:<design-id>:<lane> --cwd <worktree-path> --env MANA_WORKER=1 --no-focus`，随后 `herdr agent start <arch-name> --kind pi --pane <pane-id> -- --exclude-tools ask_question`（**不传 `--model`**，§2 禁令同样适用——多样性来自 lane 独立性，不来自线路差异）。start 返回后按 §2 的启动后校验确认 agent 名已注册（只读 lane 同样可能被半成功 pane 静默占住）。brief 内联草图要求（references 随 `bash scripts/mana-install.sh` 一起装入 `~/.omp/agent/skills/mana/references/`）：要求各候选**结构上互不相同**的整体形状——不是同一形状里的点修；类型、签名与模块边界清晰，公开面小，内部隐藏复杂度。
   - **C 交叉评审与合成**：用**另一条**只读 lane 按 intake「设计审查四红旗」逐一筛选每个候选，命中红旗即否决；再按**接口深度**比较可行候选——公开面越小、藏起的复杂度越多越好。合成一份 design package，`Synthesis decision` 必须记录：选了哪个基底、吸收了什么、否决了什么及原因；单候选直接通过不合规。
   - **D 交付**：design package 写 `.mana/<design-id>/design.md`（含背景、选定架构与取舍、候选对比、放弃理由与风险防范），各候选原样留 `.mana/<design-id>/candidates/<n>.md`；对 CTO/用户的回复只给结论 + 关键证据 + 待决问题，不贴整份长文。
   - **E 偏离即信号**：进入实现后，偏离 sketch 要 surfaced 而不是默默吸收；同形偏离反复出现即回炉重设计。但本入口不写实现代码，实现归 `/mana run`。
   只读边界：不改业务代码、不 push、不 merge、不改 Issue、不写 `.mana/<run-id>/state.json`（`.mana/` 下只允许写 `.mana/<design-id>/`）；sketch 与评审 lane 用完按 §0.8 回收并双 `not_found` 验证；重复执行同一 `<范围>` 新建 `<design-id>`、不覆盖既有产物（确要覆盖须显式说明）。
8. **prototype**：`/mana prototype <决策问题>` 是只读原型入口——开独立只读 Pi lane（dispatch 同 §2：`herdr tab create --label run:<probe-id>:<lane> --cwd <worktree-path> --env MANA_WORKER=1 --no-focus`，随后 `herdr agent start <probe-name> --kind pi --pane <pane-id> -- --exclude-tools ask_question`，**不传 `--model`**；brief 用 `~/.omp/agent/skills/mana/references/prototype-switcher-prompt.md`）。start 返回后按 §2 的启动后校验确认 agent 名已注册（只读 lane 同样不得被半成功 pane 静默占住）。用最轻的栈做 throwaway 多变体原型，用观测量回答一个具体决策问题，原型永不进主干。五步（每步有产出与停止条件）：
   - **定决策**：先写清这个原型为哪个决定服务（布局 / 交互 / 密度，或行为·时序·方案取舍），决策一句话写进产物；**没有决策就没有原型**——说不出要决定什么就停，要结构转 `/mana architect`，要实现转 `/mana run`。
   - **取材**（仅当设计空间开放）：找先例、列 moodboard 供 CTO/用户挑方向，产出为方向清单；方向已定则跳过并在产物里写明「方向已定，跳过取材」。
   - **throwaway 构建**：隔离 scratch 目录（默认 `.mana/<probe-id>/`，可按 CTO 决策用仓库外自指定 scratch 路径但必须记进产物），用最轻的栈（vanilla HTML/CSS/JS 或最小脚本），不引生产框架、不写测试、不做抽象；显式声明这是 throwaway；停止条件为 scratch 路径与构建说明已记进产物。
   - **多变体 + 一个 switcher**：比较备选时把各变体放在**一个开关**（按钮或按键）后面，每变体有标签；单变体不算原型价值——确属单变体时须写明理由并改判为「草稿」而非原型。
   - **观测量即测试**：按匹配面验证——CLI/脚本类用输出、时序、计数（每变体记命令 + 实际输出）；UI 类只做到「能渲染 + 人工看」，**不承诺自动截图**（本仓无 control-ui/playwright 类实机驱动）；停止条件为每个变体至少一条观测量或渲染确认。
   - **交付**：呈现变体、证据（观测量/渲染结果）、取舍与**建议**，并明说原型是 throwaway、不是可交付代码；产物写 `.mana/<probe-id>/probe.md` + `variants/<n>/`；建议方向交回 `/mana architect`（要结构）或 `/mana run`（要实现）。
   与 architect 的分工：architect 决定**结构**、不写代码；prototype 决定**行为/交互/时序**、原型永不进主干、不得被当作实现复用；两者都不 landing，落地归 `/mana run`。
   硬边界：原型代码永不进主干（不 push、不建 PR、不 merge、不落业务目录）；scratch 目录可留（便于复看），但 prototype lane 用完按 §0.8 回收并双 `not_found` 验证；不写 `.mana/<run-id>/state.json`（`.mana/` 下只允许写 `.mana/<probe-id>/`）；不改 Issue；命令模板**不传 `--model`**（多样性来自 lane 独立性）。
9. **veri**：`/mana veri <目标>` 是只读验证技能生成入口，含 init/doctor/status 三口；`maintain` 口见下（取自 pstack /maintain-verification-skill，改写引用，MIT Copyright 2026 Lauren Tan），brief 用 `~/.omp/agent/skills/mana/references/veri-generator-prompt.md`，dispatch 同 §2（`herdr tab create --label run:<target>:<lane> --cwd <worktree-path> --env MANA_WORKER=1 --no-focus`，随后 `herdr agent start <veri-name> --kind pi --pane <pane-id> -- --exclude-tools ask_question`），feature 模板用 `~/.omp/agent/skills/mana/references/veri-feature-map-template.md`：
   - **init**：三段流程——① 只读 explorer lane **五步访谈**（**Surface / Run / Drive / Observe / Isolate**，只问代码库不问用户，依据仓内 README/Makefile/package scripts）；② 生成 `verify-<app>/` 技能——SKILL.md **六节**：**Launch / Doctor / Drive / Evidence / Cleanup / Helpers**，无占位符；features/README.md 索引 + 3–5 个 feature 文件，每个四 H2 = `Sub-features` / `How to get to it (user POV)` / `Driving it with <harness>` / `Gotchas`，接 front-matter 账本四键 `last_verified_sha` / `last_verified_at` / `verdict`（`live|unit|type-only|blocked|failed|verified-unreachable`）/ `prerequisites`；③ orchestrator 亲自端到端实跑 **launch → doctor → drive 1 个 feature → 取证 → cleanup → 确认证据在 cleanup 后仍在**。**落盘写死**：工人在目标仓 `.pi/skills/verify-<app>/` 生成（工作区内）；landing 由 orchestrator 安装 canonical `~/.pi/agent/skills/verify-<app>/`，并以软链 `~/.omp/agent/skills/verify-<app>` 共用。**未被执行过的生成技只算 draft，不算交付**。veri 生态**永不改产品代码**。
   - **doctor**：只读零副作用——对已生成 verify-<app> 跑六节 Doctor 校验 + 索引卫生（features/README.md 与 sibling 文件对账）。
   - **status**：只读清单——verify-* 技能、feature 数、每个 feature 的 `last_verified_sha` / `last_verified_at` / `verdict`，并给出相对 `origin/main`（及超天数）的陈旧度。
   - **maintain**——功能地图例行对账（source wave brief 模板用 `~/.omp/agent/skills/mana/references/veri-maintain-prompt.md`）：三结果 **`clean|changed|blocked`**——`clean`（无 verify-<app> 或无需改）/ `changed`（只装已证实的修正，≤1 个 PR）/ `blocked`（逐项写明挡点）。Pass 0–6：**0 定位目标**（无 verify-<app> 就停、指回 init）→ **1 索引卫生**（features/README.md 与 sibling 文件对账，修缺/多/重复/死条目）→ **2 source wave**（每 feature 一条只读 lane，峰值 ≤ `max_parallel_lanes`，不传 `--model`；孩子只读、不驱动、不改文件）→ **3 reconcile**（每 feature 有摘要即齐；除非有具体源码路径不得判缺失）→ **4 live pass**（orchestrator 独占驾驶：每 feature 至少一次；三不变量——doctor 不变量、证据不被 cleanup 吃掉、残留必须清理；`verified-unreachable` 必须写明具体前置条件与尝试路径）→ **5 triage**（doc drift / harness gap / product gap——product gap 记录上报、不进 PR）→ **6 出 PR 或停**（`changed` 时转 intake、经 `/mana run` 出 ≤1 PR）。`--source-only` 只跑 source wave，结果标 **partial**，不得当作 `clean`。编辑范围只限 verify-<app> 自身目录，**永不改产品代码**（行为不对 = doc drift 修地图或 product gap 上报，不纸盖）。
   - **formal & statechart**（形式化检验与状态机可视化）：
     - `init --formal <目标>`：针对并发锁、状态机跃迁、重试协议等高危逻辑提炼 Invariant，生成有限状态机规范写入项目本地 `.mana/veri/<target>.spec.json`（不改产品代码），并调用 `python3 ~/.omp/agent/skills/mana/scripts/mana-statechart.py .mana/veri/<target>.spec.json` 实跑验证。
     - `statechart [spec]`：调用 `mana-statechart.py` 穷举可达状态空间，默认**双模输出**（终端 ASCII-art + Mermaid `stateDiagram-v2`）；检测到不变式违例或死锁时输出**最短反例路径**（Shortest Violation Path）并返回非零码。
     - `maintain --formal [spec]`：结合 `git diff` 审计状态机规范与业务代码一致性，输出三分类判定：**`in-sync`**（规范与实现一致）/ **`code-bug`**（代码破坏不变式，记录上报、永不直接改产品代码）/ **`spec-drift`**（业务契约有意变更，仅更新 `.mana/veri/<target>.spec.json`）。
   - 通用约束：lane 数 ≤ `max_parallel_lanes`；dispatch **不传 `--model`**；explore lane 只读（受 safe-guard `~/.pi/**` 用户级硬拦约束）；`/mana veri` 的 PR 上限 1。
10. context 是只读入口。需要改动时转 intake；已有已授权 Issue 时转 run。不得在 context 静默派发 worker、修改 Issue 或扩大授权（architect 第 7 条、prototype 第 8 条、veri 第 9 条与 how/why 的只读取证 lane——第 1/2 条 Complex/并行取证路径——是仅有的五个显式例外）。

### run（已批准 Issue）

1. 先按「run 单 owner 执行入口」的 ①–⑤ 顺序：建 `run:<run-id>:lock` tab → 暂存 `tab_id`/root `pane_id` → 起持锁 shell → 确认持锁 → **在持锁 shell 内**初始化 state 并把该 tab 的 `tab_id`/root `pane_id` 写进 `orchestrator_tab_id`/`orchestrator_pane_id`；之后才执行以下写入与 mutation。读 Issue 全文与已有评论（forge CLI），确认已批准的子任务分解与授权范围：`autonomous_landing` 缺省为 `true`，仅 `--manual-landing` 时为 `false`，并写入 state；缺任一项 → 只回 intake，不 dispatch。
2. 把可检查的终态写入 state 的 `goal` 字段；当前 OMP runtime 暴露 `/goal` 或 goal tool 时同步 arm。**goal runtime 只是便利层**：`state.json` + `~/.omp/agent/skills/mana/scripts/mana-heartbeat.sh` 心跳才是唯一权威续航机制，goal runtime 丢失、被压缩失效、或当前 runtime 未暴露 goal 工具，都**不构成 run 中断**，也不得作为停止理由。终态未满足不得因 worker 结束而停机。
3. 写 lanes 表进 state.json：`{run_id, base_ref, authorization{...,tier_grants}, goal, max_parallel_lanes, orchestrator_tab_id, orchestrator_pane_id, lanes: [{id, kind: readonly|code, target, acceptance: [命令或可观察断言], head_sha, verdict, tier, tier_grant, guard_output, branch, workspace_id, tab_id, pane_id, agent_name, attempt: <整数，从 1 起；1＝首轮，2＝唯一一次重派>, superseded_by_agent: <被当前 agent 取代的旧 agent 名，首轮为 null，用于重派对账>, model: <provider>/<id>（启动后回读取证）, max_wall_minutes, max_rounds, retry_mode, status: planned|running|verifying|verified|reclaimed|landed|blocked|failed}]}`。`tier_grant` 记命中的 grant 索引，`guard_output` 记守卫命令的实际输出摘要。
   - **验证账本**：`head_sha` 记验收通过当时该 lane worktree 的 `git rev-parse HEAD`；`verdict` ∈ {`live`, `unit`, `type-only`, `blocked`, `failed`}，每个值由哪类 acceptance 支撑：`live`＝真实服务/端到端断言实跑通过，`unit`＝单元或静态断言实跑通过，`type-only`＝只做了类型检查或文本断言（未实跑业务路径），`blocked`＝lane 被 blocker 挡住未完成验收，`failed`＝acceptance 实跑失败。结论只在其 `head_sha` 上有效。
   - **失效规则**：任何产生新 commit 的动作（重派、打回修复、改代码后重验）之后，旧 `head_sha` 上的 `verified`/`landed` 结论一律作废，必须在新 `head_sha` 上重跑 acceptance 才可恢复；恢复时以新 `head_sha` + 新 `verdict` 覆盖账本。
   - **重派账目**：`attempt` 从 1 起，`1`＝首轮，`2`＝唯一一次重派（§3 第 2 条）；第 2 轮生效时旧 agent 名移入 `superseded_by_agent`，`agent_name`/`pane_id` 更新为新值——旧 agent 名由此保留，可与 pane/agent 回收 `not_found` 证据、合并 brief、`decisions.tsv` 三处互证对账。
   - **决策轨迹落盘**：编排者把 `state.decision_log` 的每条决策在持锁 shell 内同步写到 `.mana/<run-id>/decisions.tsv`（同源同内容；`.mana/` 不进版本库，工人不写它）。**写 state / 写 decisions.tsv 一律走 canonical 工具 `python3 ~/.omp/agent/skills/mana/scripts/mana-state.py`**（`append-decision` / `set-lane` / `set-run`，原子写回），**禁止临时 `/tmp` 脚本**：`append-decision RUN_DIR --phase … --decision … --reason … --evidence … --result …`（写 `decisions.tsv` 恰好 6 列，随后调用 `mana-sync-decisions.py` 重建投影）、`set-lane RUN_DIR <lane-id> --json '<merge-object>'`（合并 lane 字段，`status` 取八值枚举 `planned|running|verifying|verified|reclaimed|landed|blocked|failed`）、`set-run RUN_DIR --json '<merge-object>'`（合并顶层字段如 landing/drift/postmortem）。表头固定 6 列：`time<TAB>phase<TAB>decision<TAB>reason<TAB>evidence<TAB>result`（`<TAB>` 为制表符，每行恰好 6 列）。留档口径：`evidence` 可截断到判定所需的最小片段，但脏树处置（§3 第 2 步 ① 取证）的 `evidence` 必须含 `git diff --stat` 汇总行与至少一处代表性 hunk（`git diff` 原文），截断须注明范围（如「…中间省略 N 行…」），不得以截断掩盖语义改动。每次初始化或更新 `state.json`（含 lane 状态跃迁 `planned -> running -> verified/blocked/reclaimed`）及写入 `decisions.tsv` 后，编排者同步执行一次 `python3 ~/.omp/agent/skills/mana/scripts/echo-discussion-sink.py --sync-mana <repo>/.mana/<run-id> || true`（当环境含 `MANA_ECHO_LIVE=1` 时即时将看板与步骤回复同步至 `41490/ipi` `echo` 讨论分类，未设时仅更新本地 `echo-state.json`）。
   - **重试与预算字段**：`max_wall_minutes`（默认 30，lane 首次 dispatch 时写入）＝该 lane 的墙钟预算；`max_rounds`（默认 2）＝§2/§3「同一 lane 最多 2 轮」的那个数——两处只是同一字段的两个视角，不是两个数；`retry_mode` ∈ {`network`,`context-overflow`,`tool-error`,`none`}＝该 lane 当前失败的归类，每次重投前更新。
   - **重试分类表**（每次重投前先归类，动作落 `decision_log`/`decisions.tsv`）：

     | `retry_mode` | 识别信号 | 动作 | 消耗 `max_rounds` | 消耗墙钟 | 记什么 |
     | --- | --- | --- | --- | --- | --- |
     | `network` | 屏幕原文含 `502` / `timeout` / 连接错误 / `rate limit`（含 prompt 未投递、连接中断） | 原样重投同一 lane 同一 brief | 否 | 是 | `decision_log` 一行 |
     | `context-overflow` | 屏幕显示反复 `read`/`sed -n` 同一文件、或 `compact` 相关提示、或上下文百分比异常回落 | 先按 §0.7 跑 compaction 扩展自检取证，再缩小文件边界后重投 | 是 | 是 | `decision_log`（含取证与新边界） |
     | `tool-error` | 工具/宿主侧确定性错误 | 记 `state.blocker` + 原文；**不自动换线**（CTO 决策：工人只用 pi 默认线路，编排者仅按 §2 回读取证），也不自行换 brief 反复试 | 否 | 否（记账后即上报） | `state.blocker` + `decision_log` |
     | `none` | 无可重试的失败 / 不许重试 | 不重试，直接置终态 `blocked`/`failed` | — | — | 终态 + `decision_log` |

     **静默时长与会话记录数不能区分这两类**（`network` vs `context-overflow`）：归类必须看屏幕原文，禁止仅凭静默时长、会话记录数不增、文件 mtime 未变等统计特征判定。

   - **墙钟超时不等于失败**：超过 `max_wall_minutes` 时不得直接判 `blocked`/`failed`，必须先 `herdr agent get`/`read` 取证，再按 §0.7 裁决（prompt 未投递 / 配置漂移 / 真 `BLOCKED:`）；裁决结果写 `decision_log`，取证仍无定论才置 `blocked`。
   - **并发上限**：state 顶层 `max_parallel_lanes`（默认 2）只约束**同时处于 `running` 的 code lane 数**，readonly lane 不计入；达到上限时新 lane 保持 `planned`，直到有 code lane 离开 `running` 再派发。

4. 预检（已脚本化为 `~/.omp/agent/skills/mana/scripts/mana-preflight.sh`，任一项失败非 0 即停，run 启动先跑它；下述清单即脚本覆盖的语义）：`HERDR_ENV=1`、`herdr status`、Pi 入口、push/forge 认证/CI 通道，确认本 pane 已启用自主模式（`printenv MANA_AUTONOMOUS` 为 `1`，否则 safe-guard 会在 run 中途弹确认），确认工人侧三处扩展（§0.7）已装入 `~/.pi/agent/extensions/` 且三条 `*_SELFTEST=1 bun …` 全绿、`~/.omp/agent/config.yml` 含 `ask: {timeout: 30}`，读出 pi 当前的默认线路写入 `state.worker_model`（**仅记录与对照，不改写、不传派发参数**）：`jq -r '.defaultProvider + "/" + .defaultModel' ~/.pi/agent/settings.json`（缺任一字段即预检失败，不得猜），并**先算 tier**：对每条 lane 的 `target` 路径跑 `check-mana-grant-scope.py --paths <paths> --allow-path ...`。未被 `tier_grants` 覆盖的 tier B lane 在这里一次性汇总上报 CTO（一个 run 最多问一次），获批后写入 `tier_grants` 再派发。缺任一预检项现在报，别等 N 条 lane 跑完。pig 为可选工人线路：预检 f 段（pig 门）仅在 pig 二进制在位时校验 pig 侧 herdr 状态扩展（`~/.pig/agent/extensions/herdr-agent-state.ts`）的装机与 `reportArgs` 自检，未装 pig 则 SKIP 不拦。契约回归面以 `node checks/all.check.mjs` 为准：一条命令跑完全部 `checks/*.check.mjs` 的无参数断言与 `--self-test` drill 两种模式（`--only <子串>` 单点排查）；不得以手写 `for f in checks/*.check.mjs` 枚举当回归面依据——漏列即漏验。预检 d 门的契约回归面由 `~/.omp/agent/skills/mana/scripts/mana-selftest.sh --quick` 承担；全仓自检（含五扩展内联自检与守卫/run 锁/issue 的自检与测试）用 `bash ~/.omp/agent/skills/mana/scripts/mana-selftest.sh`。
5. 若新增 lane、扩大文件/路径边界或改变 acceptance，回 intake 更新 Issue 后重新获得一次 CTO 授权；不偷渡范围。

### resume（崩溃/重启恢复）

`/mana resume <run-id>` 是第四个互斥入口：对账阶段只读恢复既有 run 的监督上下文；它不替代 intake 或 run。对账完成后，新会话按「run 单 owner 执行入口」的既有接管流程（同样按 ①–⑤：先建自己的 `run:<run-id>:lock` tab，暂存 id，起持锁 shell，确认持锁，再在锁内初始化/重读 state），在原 owner 已停止且锁已释放时取锁并重读 state，成为新的 run owner；随后在持锁 shell 内按 run 流程执行必要 mutation、重派和后续监督。

1. 重读 `<repo>/.mana/<run-id>/state.json` 和对应 Issue 全文及已有评论。找不到 state 时只报告缺失，不猜测、不重建。
2. 逐 lane 对账：运行 `herdr agent get <name>` / `herdr pane get <pane-id>` 检查存活情况（lane 在 `run:<run-id>:*` 专属 tab 里；崩溃遗留的 `run:<run-id>:*` tab **不自动清理**，只列出待人工关闭，不得误关非本 run 的 tab），并在登记的 worktree 中运行 `git -C <worktree> rev-parse HEAD`，与 state 中记录的分支和 SHA 对照；记录最后证据。
3. `verified|reclaimed|landed` lane 不重做；仍存活的 lane 重新挂回监督。对已死亡 lane，新 run owner 在持锁 shell 内记录合成 postmortem（lane、失败模式、最后证据）到 `decision_log`，再按合并 brief（§2 模板）重派：拼 brief 前必须先读旧 agent 的最终状态行原文（`DONE:`/`BLOCKED:` 逐字）与该 lane worktree 的 head SHA（`git rev-parse HEAD`；未提交则逐字附 `git status --short` 原文），连同原始 brief 全文与全部后续指令一次投齐；同一 lane 的重派计入其 `max_rounds` 上限（默认 2，见 §1 run 第 3 步），并按 `attempt` 语义推进——第 2 轮按 §3 第 2 条顺序换 fresh agent。
4. 新 run owner 按 state 继续监督、验收并报告完整终态，不把存活/完成状态建立在会话记忆或推测上。

Issue #8 验收原文：

> 在 run 中途 kill 编排者后执行 /mana resume <run-id>：不重复派发已完成的 lane，死掉的 lane 被重派，最终报告完整。

## §2 dispatch

**线路只有一条规则：人工预配置好的 pi 默认线路**。**不存在按 lane 指定或升级线路的口子**（含 verifier lane 在内，每次工人 pi 一律使用默认线路）；orchestrator 不传 `--model`、不改写 `state.worker_model`，只做事后回读取证：工人 pi 启动时按 `~/.pi/agent/settings.json` 的当前默认线路直接使用，orchestrator 启动后回读实际线路写进 state 取证（见下条）。

- 每条需持续会话的 lane（pi 线路；pig 分支见下条）：**一 lane 一 tab**——用 `herdr tab create --label run:<run-id>:<lane> --cwd <worktree-path> --env MANA_WORKER=1 --no-focus` 开本 run 专属的独立 tab（**不再从编排者 pane split**，人类 tab 保持干净、pane 不越叠越窄；`--env` 落在 tab 的 shell 上，pi 继承）。读取返回的 `.result.tab.tab_id`、`.result.root_pane.pane_id`（**`tab create` 返回 `.result.tab` 与 `.result.root_pane`**）与 `workspace_id` 后直接启动：`herdr agent start <agent-name> --kind pi --pane <pane-id> -- --exclude-tools ask_question`（`--` 之后是 pi 原生参数；**不带 `--model`**——线路由 pi 启动时按配置默认顺势使用）。`<agent-name>` 和 branch 必须唯一；`tab_id`/`pane_id` 写入 state（`lanes[].tab_id`/`lanes[].pane_id`）。
- **启动后校验与限一次自愈（通用条目，适用于本文件所有 `herdr agent start` 调用点）**：`agent start` 是**半成功敏感**操作——start 返回的 JSON 可能没有 `result` 键，但 pi 进程其实已在 pane 里跑起来（`herdr pane get <pane-id>` 显示该 pane 有 `agent`、`herdr pane read` 见 TUI），只是 **agent 名没注册**（run #38 实测形态）。**唯一通过判据是 `herdr agent get <agent-name>` 成功返回具名 agent**（形如 `name=<agent-name>`、`agent_status=idle|working`），不能只看 start 的返回 JSON。因此 start 返回后**立即**校验：`herdr agent get <agent-name>` 报 `agent_not_found` 且目标 pane **非空**（`herdr pane get <pane-id>` 有 `agent` 字段、`herdr pane read` 已有进程输出）即判**半成功**——pane 被无人认领的 pi 进程占住，此后 `agent get` 恒 `agent_not_found`、再次对同一 pane `agent start` 恒报 `agent_pane_busy: agent target pane <pane> is not an available shell`，lane 会静默卡死。半成功时**限一次自愈**：① `herdr tab close <tab-id>`（连同其中的无人认领 pane 一起收掉）；② 重新 `herdr tab create --label run:<run-id>:<lane> --cwd <worktree-path> --env MANA_WORKER=1 --no-focus` 取新 `tab_id`/root `pane_id`，state 同步更新 `tab_id`/`pane_id`；③ 重新 `herdr agent start <agent-name> --kind pi --pane <新 pane-id> -- --exclude-tools ask_question`（agent 名可复用——旧名未注册即仍可用；**不带 `--model`**）；④ 再跑一次上面的 `agent get` 校验。**只自愈一次**；再次失败则**不静默、不死循环**：把 `blocker`（含 start 原始返回、`agent get` 结果、pane 现状三样证据）写入 state 并上报，且**不得把 pane 留在无人认领状态**——上报前先 `herdr tab close` 收掉该 tab。**额度语义**：半成功是**环境问题而非工人问题**（agent 名注册发生在 brief 投递之前，工人尚未参与，按 attempt 计会误伤工人并把一次环境抖动记成一次工人失败），故本条 close/split/start 自愈**不推进 `attempt`、不消耗 `max_rounds`**，只在 `decision_log`（同步 `decisions.tsv`）记一行。与 §3 的 `attempt=2` 重派区分：重派是**工人侧**失败后换 fresh worker 走完整流程并按 attempt 规则消耗一轮额度；本条是 dispatch 内的**环境侧**自愈，不换 worker、不投 brief、不碰 attempt。**pig 线路不适用本条**：pig 不用 named agent（`herdr agent start` 根本不参与，直接 `herdr pane run <pane-id> pig -a`），没有 agent 名可校验，pane 侧异常按 §2 pig 分支处理。
- **pig lane 分支（可选工人线路；除本条所列差异外，其余规则与 pi 线路共用）**：herdr 不识别 pig（`--kind` 无 `pig` 取值、无屏检测），**不用 named agent API，全程走 pane API**——tab create 同上条（取 `.result.root_pane.pane_id`，`--env MANA_WORKER=1` 照带），随后 `herdr pane run <pane-id> pig -a`（`-a` 跳过项目信任提示；herdr 对 pig 的状态感知靠 pig 侧自报扩展 `~/.pig/agent/extensions/herdr-agent-state.ts`，扩展从 `~/.pig/agent/extensions` 自动发现、无需 `-e`，装机由 `bash scripts/mana-install.sh` 的 cond 映射把 herdr 自报扩展**与工人侧四份**（`mana-worker`/`mana-worker-compact`/`precommit-review`/`safe-guard`）一并装到 `$PIG_HOME/agent/extensions/`——pig **只从该目录与受信 `.pig/extensions` 加载、永不读 `~/.pi`**（`pig docs show extensions` D2），pi 侧那份对 pig lane 不可见；全局 `~/.omp/agent/skills/mana/scripts/mana-preflight.sh` f 段 pig 门校验五份在位并对 herdr 扩展跑 `reportArgs` 自检，缺任一份即 FAIL 点名文件；**不传 `--model`**，与 pi 同策略，线路靠事后回读取证）。pig lane 的 `agent_name` 记 pane id：`herdr agent get/read/wait` 均以 pane id 为 target。打回/重投不用 `herdr agent prompt`/`herdr agent send-keys`（对 pig 报 `agent_not_ready: not an active named agent`），改用 `herdr pane send-text <pane> <text>` 紧接 `herdr pane send-keys <pane> enter` 投递。
- **实际线路靠回读取证，不靠锁（pi/pig 两条线路共用本条结论，仅取证路径分线路）**：每条 lane 启动后读会话 jsonl 的**首条** `type == "model_change"` 记录的 `provider`/`modelId` 写入 `state.lanes[].model`，以事实值为准：与 `state.worker_model` 不一致时在 state 记一行原因（run 期间 pi 默认可能已被切换），不因此停 lane。运行中 jsonl **新增** `model_change` 属中途换线：记 `blocker` 与原文上报，不自行换回。取证路径：pi 用 `herdr agent get <agent-name>` 取 `agent_session` 指向的会话 jsonl（`pi --list-models` 非交互模式不可用，勿用）；pig 的 `agent_session` 在 herdr 0.9.0 下恒为 null（即使自报扩展带了 `--agent-session-path`），改扫 `~/.pig/agent/sessions/<slug>/*.jsonl` 里**最新的那份**，同样读首条 `model_change`。
- **默认线漂移处理规则（line drift；本仓第四种漂移，与既有技能漂移 #27/配置漂移 §0.7/格式化漂移 #61 三类显式区分，对照 AGENTS.md 表）**：
  - **定义**：`~/.pi/agent/settings.json` 当前默认线 ≠ run 的 `state.worker_model`，或某 lane 会话 jsonl 首条 `model_change` 与该默认线不一致，或运行中出现**新增** `model_change`——三者任一即漂移。
  - **取证**：截获 settings 当前 `defaultProvider`/`defaultModel`、`state.worker_model`、jsonl `model_change` 原文与时间戳，四样一起留档。
  - **处置**：不自行切线、不改写 `state.worker_model`（预检对两者均只读，`~/.omp/agent/skills/mana/scripts/mana-preflight.sh` 线路门 run 启动即对漂移 FAIL，fail-closed；漂移基线由环境变量 `MANA_RUN_ID` 指向本 run 的 `<repo>/.mana/$MANA_RUN_ID/state.json`，未设或无该 state 记 fresh run 不判漂移，**不得**把其它历史 run 的 worker_model 当基线）；记 `decision_log`（同步 `decisions.tsv`）+ `blocker`（含 baseline、当前值、settings 摘要、时间）并上报 CTO。
  - **容量/不可用 ≠ 漂移**：线路门三态冒烟的 `capacity`（额度/速率/并发）与 `unavailable`（连接/认证等）是**线路健康态**，漂移是**基线一致性态**；两维独立判定、独立文案，容量恢复不等于漂移消除，反之亦然。
- 工人侧三处扩展（§0.7）由 `MANA_WORKER=1` 自动接管，brief **不再需要**逐条交代 `PI_SKIP_REVIEW=1` 之类的绕过技巧；brief 只写业务边界。
- **brief 必须给「真门禁清单」**（§0.10 的落地手段）：一句话列出本 lane 的判据命令（如 `make -C src/tests lint`、`make -C src/tests run`、`node checks/all.check.mjs`），并显式加一句「宿主工具（pi-lens / IDE 等）对非本语言文件的诊断不构成门禁，不要据此改代码；若确认为误报，记进『决策』段即可」。缺这一句时工人会把面板红点当必改项 —— 实证见 §0.10（nrc `nrc-9-live` 空转 70+ 分钟）。
- Pi brief 用三段式（借 pi-crew 的 `goal/context/instructions`）：`goal` 一句话写完成态与判定方式；`context` 只放仓库里查不到的事实（CTO 已批准的范围与决策、lane 边界）；`instructions` 每条一个动作或一条禁令，末尾给停止条件。另需包含：逐条 acceptance 命令、**真门禁清单**（见下条）、文件/路径边界、禁触共享只读资源、禁 push/PR/merge/关闭自身 pane、禁运行 `/review` 与 `/end-review`、禁提问（要决策就自决并写入『决策』段）、交付洁净契约（`DONE:` 前工作区必须洁净，见下条）、交付格式。brief 与合并 brief 必须全程钉住原 Issue（固定携带 `Issue: <url> #<n>` 与 `Acceptance (verbatim)` 原文）及批次基线 `starting_sha`（`instructions` 首条要求工人编辑前核对 `git rev-parse HEAD` 等于 `starting_sha`，不一致立即报 `BLOCKED:`）；派发时可通过 `--env MANA_LANE_ALLOW_PATHS="<glob1,glob2>"` 与 `MANA_LANE_EVENTS_PATH` 启用事前写路径拦截与事件流落盘。改动落在 `tier_grants` 内时，acceptance 必须包含一条 `python3 ~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py --base origin/main --allow-key <前缀>`，让工人在自己的 worktree 内先自证键范围。不得要求 worker 自开 PR、merge 或关闭自身 pane，也不得把决策委派给工人。
- 工人交付：完成所有工作后只输出一个机器可解析的最终状态行，且**首字符必须为** `DONE:` 或 `BLOCKED:`；随后列出结构化 handoff 字段（`starting_sha` / `commit_shas` / `changed_files` / `checks` / `blockers`）与证据（命令输出/路径/diff 摘要）。未出现该前缀的自然语言“完成”不是终态，orchestrator 必须 `read` 后追问，不得回收。**交付洁净契约**：输出 `DONE:` 前该 lane worktree 的工作区必须洁净——`git status --short` 输出为空。提交后由宿主工具自动产生的**纯格式化**改动（如 pi-lens deferred format 留下的改动），按 CTO 方案 C **一律 `git checkout --` 丢弃，不与成果一并 commit**；**判定读数方法见 §3 第 2 步 ② 归类**（同一口径，§2 §3 不各写一套）。底线不变：不得以「保持工作区干净」为名丢弃任何**语义**改动——语义改动必须打回让工人自己 commit，工人已收尾或不可用时编排者方可代 commit 并在 `decision_log` 标注「编排者代 commit」。
- 工人 `BLOCKED:` 后必须紧跟两行：`QUESTION:` 与 `RECOMMENDED:`（工人自评的建议项）。这是 needs_input 而不是失败：orchestrator 先在授权范围内按 `RECOMMENDED` 自决，写入 `state.decision_log`，再按 attempt 规则重投——`attempt=1` 可 `herdr agent prompt` 复用同 pane 投递自决结论；`attempt=2` 必须换 fresh agent（按 §3 第 2 条顺序：回收旧 pane → 双 `not_found` → 新 pane + 新 agent，仍不传 `--model`），并把自决结论写进合并 brief（见下）的「历次后续指令」与「已作出的自决结论」字段。重投最多 2 轮——即该 lane 的 `max_rounds` 字段（默认 2，见 §1 run 第 3 步），与 `attempt ≤ 2` 是同一上限的两个视角；超限置 `blocked`；只有决策触及 tier 判定/授权边界/§0.6 红线才上报 CTO。**不要在 run 中途把工人的问题原样转给 CTO**。
- `agent_prompt_stalled` 或 wait timeout 不代表未投递或失败；先 `herdr agent get/read`，不得重复 prompt。实际确认 UI 按 §0.7 裁决。

### 合并 brief 模板

采纳 pstack（cursor/plugins `pstack` 0.15.6，commit `23e4138d`）的 “Fresh subagents by default” 语义：默认每次重派都是 fresh worker，不靠 interrupt-chained resume 续会话——那会静默丢指令。brief 必须**合并**：原始 brief 全文 + 之后所有指令 + 前一 agent 的最终状态与现场，一次投齐；禁止摘要、禁止「同前」「见上」。

```text
【合并 brief】<lane-id> 第 <attempt> 轮

## goal
<原始 brief 的 goal 全文，逐字>

## context
<原始 brief 的 context 全文，逐字>

## instructions
<原始 brief 的 instructions 全文，逐字>

## 历次后续指令（按时间顺序，逐条原文）
- [<轮次+来源>] <指令原文>   # 来源 ∈ {编排者打回, BLOCKED 自决重投, resume 指令}

## 前一轮最终状态行（逐字）
<`DONE:` 或 `BLOCKED:` 开头的那一行原文>

## 前一轮现场
- 分支：<branch 名>
- head SHA：<git rev-parse HEAD 输出；若已提交>
- 未提交则写明工作树脏，并逐字附 `git status --short` 原文

## 前一轮验收失败实际输出（编排者复跑原文）
<命令 + 原样输出，非「验收失败」之类描述>

## 已作出的自决结论（来自 state.decision_log）
<每条：决策 + 理由 + 证据；无则写「无」>

## 本轮 acceptance 命令清单
<逐条命令>

## 停止条件
<逐条；与原始 brief 一致或显式收窄>
```

`goal`/`context`/`instructions` 三段必须全文搬入（不是摘要）；凡是发生重派（打回修复、BLOCKED 自决重投、resume 重派）都改用本模板投递。

### 审批模式与真实授权门

- **真实的人为门是 `~/.omp/agent/extensions/safe-guard.ts`**（本仓库 `extensions/safe-guard.ts`），不是 OMP 内置审批：该扩展在 `tool_call` 钩子里匹配 `DANGEROUS_PATTERNS` 后调用 `ctx.ui.confirm("⚠️ Dangerous Command", ...)`，**完全不读 `tools.approvalMode`**，所以 yolo 拦不住它。
- 该扩展已加**启动时一次性授权**开关：`MANA_AUTONOMOUS=1`（或 `OMP_SAFE_GUARD=off`）时跳过 bash 危险命令确认，改为 `ui.notify` warning 审计；受保护路径（`.env`、`.git/`、`.ssh/`、`node_modules/`、`.omp/`）的确认与无 UI 时的硬阻断**不变**——密钥/认证红线不因自主模式放开。自检：`bun checks/safe-guard.check.mjs`（5 组断言：默认必确认、自主模式放行且通知、受保护路径仍拦、无 UI 硬阻断、pattern 回归）。
- 因此自主 run 的启动形态是 `MANA_AUTONOMOUS=1 omp`；建议把 `export MANA_AUTONOMOUS=1` 写进 `~/.bashrc` 作为默认，交互式 pane 天然满足，单次恢复人工确认用 `MANA_AUTONOMOUS=0 omp`。OMP 侧 `tools.approvalMode` 默认已是 `yolo`，`omp --approval-mode yolo` 只是显式化：**别把 yolo 当作 safe-guard 的开关**。策略优先用 `deny`/`bash.patterns` 拒绝危险命令，不要用 `prompt`——headless run 里 `prompt` 等于静默停摆。
- Pi 工人**没有**审批层：`@earendil-works/pi-coding-agent` bundle 内不存在 `approvalMode`/`autoApprove`，`hasUI`/`ui.confirm` 是扩展概念。但工人的交互门来自扩展，共三处，全部由 `MANA_WORKER=1` 关闭/降级（§0.7）：提问工具被封、危险 bash 只告警、`precommit-review` 整门关闭。带 `MANA_WORKER=1` 的 lane 停住只可能是 prompt 未投递、上下文或模型自报 `BLOCKED:`。
- `herdr agent prompt` 参数形态：`herdr agent prompt <TARGET> <TEXT> --wait --timeout <MS>`——位置参数必须在前、选项在后（写反报 `unknown option: <text>`）；`--timeout` 单位是**毫秒**且必须与 `--wait` 同用（否则报 `--timeout requires --wait`）。
- 结论：人为门只剩两处——(a) 宿主扩展的确认（OMP 侧用 `MANA_AUTONOMOUS=1`、Pi 工人侧用 `MANA_WORKER=1` 一次性关掉）、(b) `tier_grants` 覆盖不到的变更（§0.6）。不要把审批 UI 当授权门，也不要靠临场 `send-keys` 把 UI 顶过去。

## §3 监督循环

每轮 sweep 的**第一步是固定顺序的「三读」，三读完成前不处理 lane 事件**——会话记忆不可信，压缩/恢复后尤其如此：

1. **读 state**：重读 `.mana/<run-id>/state.json`（唯一事实源）。
2. **读技能正本并比对 hash**：从 origin/main 重读本技能文件（`skills/mana/SKILL.md`）与在用版比对（可直接复制；技能装在其它路径时替换为实际路径）：

   ```sh
   git fetch origin main
   main_hash=$(git show origin/main:skills/mana/SKILL.md | git hash-object --stdin)  # 主干版 hash
   used_hash=$(git hash-object skills/mana/SKILL.md)                                 # 在用版 hash
   ```

3. **读 lane 事件**：优先用 `herdr agent wait <worker>`（可带 `--timeout`）事件驱动阻塞等待来收 lane 事件，不空转；（编排者 pane 意外空闲时）由 `~/.omp/agent/skills/mana/scripts/mana-heartbeat.sh`（可 crontab 定时的心跳兜底）负责唤醒 sweep；引用 Issue #9。每次会话触发 `/mana` 指令或 sweep 时旁路调用 `~/.omp/agent/skills/mana/scripts/echo-discussion-sink.py`（`--sync-session <session.jsonl>` / `--sync-mana "$run_dir"`）：采用 **Session 级 + 方案 A 粒度**——1 个 Session（`omp`/`pi` 会话 `.jsonl` 文件，每次 `/new` 新建会话或 `/q` 退出重启进程生成新 `session_id`）对应 `41490/ipi` Discussions `echo` 分类 `R_kgDOThYpRg` / `DIC_kwDOThYpRs4DBz3d` 下 1 个主帖动态看板（状态存 `<repo>/.mana/echo-sessions/<session_id>.json`），同一 session 内的 `/mana` 指令回合（含 `recall`/`how`/`why`/`run`）与所调度的仅按 Lane 状态跃迁 `planned -> running -> verified/blocked/reclaimed` 与 `decisions.tsv` / `decision_log` 反射及验收事件追加回复楼层，Lane 内事件用 `replyToId` 挂在该 Lane 顶层评论下；通过环境变量 `MANA_ECHO_LIVE=1` 门控线上写入，未设时仅维护本地 `.mana/<run-id>/echo-state.json` 与 `lanes/<lane-id>.events.jsonl`，任何网络或限流失败只记日志、绝不阻断 `mana` 主流程）。   `--watch-repo` 守护仅在 `MANA_ECHO_LIVE=1` 时启动（未设时立即返回，不空烧 CPU）；session JSONL 按字节偏移增量解析（水位落 `.mana/echo-parse/<session_id>.json`），每轮解析量受 `MANA_ECHO_TICK_BUDGET_BYTES`（默认 8MiB）与单文件上限 `MANA_ECHO_MAX_FILE_BYTES`（默认 256MiB）约束；引用 Issue #128。

**怀疑停滞先 read 屏**：凡怀疑 worker 停滞——无论依据是静默时长、会话记录数不增、文件 mtime 未变还是任何统计特征——第一动作必须是 `herdr agent read <worker> --source visible`。看完屏幕原文才允许归 `retry_mode`。本条把「先 `herdr agent get/read`」从 timeout 场景扩到任何停滞怀疑（Issue #129）。

**pig lane 等待语义（pane API，无 named agent）**：pig 完成一轮后 herdr 显示 **done** 而非 idle。**等本轮开始**：`pane send-text` + `pane send-keys enter` 之后**立即** `herdr agent wait <pane> --until working --timeout <MS>`——先 sleep 会错过短 working 窗口；**等本轮结束**：`herdr agent wait <pane> --until done --timeout <MS>`。`--until idle` 只在从未 working 过的初始空闲上可靠，**不得**当完成信号（工作过的空闲上必超时）。

**drift 记账**：每轮 sweep 完成后把 `drift_checked_at`（UTC ISO，如 `2026-01-01T00:00:00Z`）与是否命中漂移写回 state（`drift: true|false`）。`used_hash != main_hash` 即**技能漂移**：state 记 `drift: true` 并写明两版 hash（`drift_versions: {used, main}`），**按主干版继续执行**（以其 §0/§3 语义为准），**不得静默沿用旧版**；两 hash 一致则记 `drift: false`（no_drift）。漂移命中后的后续动作只有一条：**按主干版继续，并在 §5 报告里列出**。随后按序执行：

1. 重读 state.json；对每条运行 lane 执行 `herdr agent get <name>`，必要时 `read`；运行时长已超过其 `max_wall_minutes` 的 lane 按 §1 run 第 3 步「墙钟超时不等于失败」先取证再裁决，不直接置失败。
2. `DONE` 是 claim，且绑 SHA 前先查工作树：orchestrator 先在该 lane worktree 跑 `git status --short`——非空则**不绑 `head_sha`、不判 `verified`**，也不得先处置，必须按下面的可审计三步走（先取证再归类后处置；**取证缺失 ⇒ 不得处置**：不得 commit、不得 discard、不得绑 SHA）；处置完再重跑 acceptance 命令。
   - **① 取证**：在决定 commit 或 discard 之前，把 `git status --short` 与 `git diff`（含 `git diff --stat` 汇总行）的**原文**逐字写入 `decision_log.evidence`（同步 `decisions.tsv`）；留档口径（可截断到判定所需最小片段，但必含 `--stat` 汇总行 + 至少一处代表性 hunk，截断须注明范围）见 §1 run 第 3 步「决策轨迹落盘」。
   - **② 归类**：按 diff 原文判定 (a) 纯格式化/工具自动改写（仅空白、换行、引号、缩进、行宽重排，无语义变化）还是 (b) 含语义改动（增删改断言、逻辑、契约文本）；归类依据（支持结论的 diff 片段）一并写进 `decision_log`。
     - **判定读数方法（本口径即 §2 交付洁净契约，同一份规则）**：① 以 `git diff` 原文为准，逐 hunk 逐行读，不看统计量、不看工具自述；② **`git diff -w` 单独不足以判定纯格式化**——run #60 真实教训：orchestrator 曾按方案 C 判某次改动为「纯格式化」，`git diff -w` 显示为空，但把两侧**去掉全部空白**后逐行（乃至逐字符）比对，发现夹带了 35 条新断言（语义改动），差点误丢；`-w` 为空只是「空白差异」的必要条件，不是「无语义变化」的充分条件。③ 可复现辅助读数（只是筛子，最终仍由人逐 hunk 定夺）：`diff <(git show HEAD:<path> | tr -d '[:space:]') <(tr -d '[:space:]' < <path>)`——输出为空 ⇒ 该文件无非空白 token 变化，可进 (a) 待人读确认；输出非空 ⇒ 必含非空白 token 变化，**直接判 (b) 含语义改动，不得丢弃**（对本 issue 的实机对照见 §5 报告）。辅助读数只缩小人读范围，不替代人读；分类边界模糊时一律从宽判 (b)。
   - **③ 处置**（与 §2 交付洁净契约**同一口径**，不另立规则）：(a) 默认 `git checkout --` 丢弃（CTO 方案 C：提交后宿主工具自动产生的纯格式化改动丢弃，不与成果一并 commit）；仅当脏树同批还夹带 (b) 语义改动时，禁止只丢格式化那半边，必须整批按 (b) 打回让工人自己 commit，工人已收尾/不可用时编排者可代为 commit，须在 `decision_log` 标注「编排者代 commit」。(b) **禁止静默丢弃**：必须打回让工人 commit 或明确说明；该打回是洁净门整改、不是 §2 重试，`attempt` 不推进、`max_rounds` 不消耗；若最终决定丢弃，同样不消耗轮次，但 §5 报告 `Attention` 段必须列出被丢弃的语义改动摘要。
   处置完重跑 acceptance 命令（涉及契约 check 的回归面优先用单命令 `node checks/all.check.mjs`：一次覆盖全部 check 的两种模式；**禁止把手工枚举当「全绿」依据**——枚举漏列即漏验）：通过后（若 `state.review_lane=true`，可在候选 `head_sha` 上增派 1 条独立只读 reviewer lane，brief 用 `~/.omp/agent/skills/mana/references/code-reviewer-prompt.md`，不传 `--model`，仅读工具返回 `PASS` 才放行、`CHANGES_REQUESTED` 计入 `max_rounds`）把实际输出写入 state，状态更新为 `verified`；失败打回按 `attempt` 走（打回最多 2 轮——其 `max_rounds` 字段，默认 2，超限置 `blocked`）：
   - **`attempt=1`（首轮打回）**：`herdr agent prompt <agent> <打回指令> --wait --timeout <MS>` 复用同 pane。
   - **`attempt=2`（唯一一次重派）**：换 fresh worker，顺序固定——① `herdr tab close <旧 tab-id>`（连同旧 pane 一起收掉）；② `herdr agent get <旧 agent-name>` 与 `herdr pane get <旧 pane-id>` 双 `not_found` 验证（并确认 `herdr tab get <旧 tab-id>` 为 `not_found`）；③ 新建 tab，必须带 `--env MANA_WORKER=1`（同 §2 dispatch）；④ `herdr agent start <新 agent 名> --kind pi --pane <新 pane-id> -- --exclude-tools ask_question`（**仍不得传 `--model`**；pig 线路此步对新 pane 改 `herdr pane run <pane> pig -a`，brief 投递同样走 `pane send-text`+`send-keys enter`，见 §2 pig 分支）；⑤ 用合并 brief（§2 模板）投递。state 同步：`superseded_by_agent` 记旧 agent 名（旧名保留可对账），`agent_name`/`tab_id`/`pane_id` 更新为新值，`attempt` 置 `2`。④ 的 `agent start` 返回后同样按 §2 的启动后校验确认新 agent 名已注册——半成功属环境问题，其限一次自愈不推进 `attempt`、不消耗 `max_rounds`，与本条 attempt=2 的额度语义互不混淆。
   打回修复等产生新 commit 的动作触发 §1 run 第 3 步失效规则：旧 `head_sha` 上的结论作废，重验必须在新 `head_sha` 上重跑 acceptance，并更新 `head_sha`/`verdict`。
3. 工人报 `BLOCKED:` → 按 §2 的 needs_input 规则自决并重投（≤ 该 lane 的 `max_rounds`；attempt 语义与第 2 条一致：第 1 轮可同 pane，第 2 轮必须 fresh agent + 合并 brief）。若出现确认 UI（配置漂移）按 §0.7 查因裁决；仍不能自动放行的操作写入 state 的 `blocker` 并上报。pig lane 的 needs_input 判定不依赖 herdr 状态机——pig 扩展无法拦截 `ctx.ui.confirm/select`、`blocked` 不可自报，只认工人自报的终态三行协议：`BLOCKED:` 开头、紧跟 `QUESTION:` 与 `RECOMMENDED:`。
4. `verified` lane 立即 `herdr tab close <tab-id>`，再以 `agent get`、`pane get` 双 `not_found` 验证（并确认 `herdr tab get <tab-id>` 为 `not_found`），状态置 `reclaimed`。不得关闭非本 run 创建的 tab。
5. 所有 lane 都为 `reclaimed|blocked|failed` 才进入 landing；不得因关闭 worker 而遗失 state 或验收证据。

## §4 landing（仅 orchestrator）

1. 仅对 `reclaimed` 且 acceptance 已记录通过的 code lane：orchestrator 在 state 登记的隔离分支提交、push；有冲突则在本 run worktree 解决并重验。
   - **verified 快照推送**：每条 lane 状态转为 `verified` 后，由 **orchestrator**（不是工人；§0.4「lane 永不 push/merge」不变，本条只放开 orchestrator 侧）把该 run 分支推送到远端一次，形成远端耐久轨迹，供 `/mana resume` 对账使用——快照仅限 code lane（readonly lane 无 run 分支）。快照推送只追加新 commit——**禁止 force-push**（远端已有历史时只能追加）；禁止推 main；禁止推非本 run 创建的分支。push 失败记入 `state.blocker` 并在 §5 Attention 报告，**不阻断验收**——验收与推送是两件事。
2. 使用 forge CLI（以 `gh` 为例）建 PR：`gh pr create --head <branch> --base main "#<issue>: <summary>"`，PR body 按下方固定模板写。**PR body 是简报不是实验记录**：评审者已有 diff，body 只回答「为什么存在 / 改了什么 / 刻意不做什么 / 可能影响谁 / 怎么证明的」，一分钟内读完。squash merge 的 commit body 就是 PR body；**全文超过约 40 行就砍**；不贴完整 SHA、不罗列 lane、不写逐文件清单、不写 `CLEAN` 之类结论——细节放链接产物。分段用 `##` 标题（不用粗体引导），顺序固定：

   ```markdown
   ## Why
   <1–3 句：问题 + 做法>

   ## What changed
   <1–3 条；只在承载改动时才点名符号或路径；重命名/改指向写清两侧>

   ## Scope
   <1–3 条；必须明说覆盖什么、故意留下什么；不写逐文件清单>

   ## Tradeoffs
   <只写评审会问的取舍；没有真实取舍就整节省略>

   ## Blast Radius
   <1–2 句：谁/什么受影响、为何安全或危险；主干红灯时写出放着不管的代价>

   ## Verification
   <1–3 条；每条三件套：验收命令 + 实际输出摘要 + 绑定的 head SHA；没有实际输出的条目不许写>
   ```

3. 等 CI（如 GitHub Actions：`gh run list` / `gh run watch <run-id>`）与项目验收命令；失败则修复、重验，不能因“已授权”跳过。
4. merge 前对 PR 的真实 diff 复跑授权守卫，把命令与输出写进 state：`authorization.autonomous_landing=true` 且守卫 `exit 0` → 执行 squash merge（`gh pr merge --squash --delete-branch` / `fj pr merge -M squash -d`）；守卫非 0（越出 `tier_grants`）→ 不合并，按 §0.6 上报 CTO。`--manual-landing`（`autonomous_landing=false`）时，PR/CI 后上报 CTO。
5. PR merge 确认后，orchestrator 移除本 run worktree，删除本地/远端 feature branch，`git fetch --prune` 验证无残留；最后评论并关闭 Issue。
6. **收尾锁审计（必跑，缺证据不得报 run 完成）**：先在持锁 shell 内完成全部 state/decision 写入和第 7 步同源校验；退出后跑 `python3 ~/.omp/agent/skills/mana/scripts/mana-run-audit.py <run_dir>`，须 `verdict: CLEAN`（`flock: FREE` + `holder: none` + 无 fifo 残留）才算 run 结束。**锁外禁止写 state 或 decisions.tsv**；退出后的审计输出原文保存在 §5 最终报告，不回写 state 或在锁外修改 PR/Issue；锁内预先记录审计命令与收尾意图。**不得用 `pgrep -af 'mana-run-lock'` 代替**——持锁入口已 exec 成目标命令，按名字匹配是**假阴性**（run #3 实测：孤儿活着、`pgrep` 零命中）。审计判 `DIRTY` 时停止回收并上报；按输出点名的 pid 逐个取原文确认是本次 run 的持锁世代（`cmdline` + `wchan` + `stdin`），再 `kill -TERM`，复跑审计至 `CLEAN`。若需记录 pid/时间/原文到 `decision_log`，必须重新按 §0 取得锁后写入、退出并再次审计；**锁文件本身始终不得删改**（会分裂 inode 产生双 owner）。run 进行中做诊断用 `--expect held`：判 `CLEAN` 说明锁按设计被持有；但**持有者 stdin 是命名 fifo 时仍判 `DIRTY`**（`detached_stdin_holders` 会点名 pid）——那是死锁签名，不是健康的进行中 run。
   - **关闭持锁 tab（收尾固定顺序）**：`exit` 持锁 shell → `mana-run-audit.py` → `herdr tab close <orchestrator_tab_id>` → `herdr tab get <orchestrator_tab_id>` 必须 `not_found`。herdr **不随进程退出自动关 pane/tab**，不显式关就会留下空 tab（run #1940 实测：持锁 shell 的 pane 在 run 结束后仍在人类 tab 里残留）。
7. **决策同源校验（必跑，缺证据不得报 run 完成）**：持锁 shell 退出前必跑 `python3 scripts/mana-sync-decisions.py <run_dir> --check`，须 `decision_log` 与 `tsv rows` **条数一致**（decisions.tsv 是决策轨迹权威源，state.decision_log 只是投影；state 条目可能带 tsv 表达不了的额外键，故内容全等不可作为判据——条数不一致即漏写/多写一条决策）；不一致须在锁内先跑同步，再校验后退出（Issue #108 B 项）。

## §5 报告

锁内产生的证据与结论优先评论到对应 Issue（forge CLI）；退出持锁 shell 后只输出最终报告，不再修改 Issue/PR。最终报告含：授权范围、lane 表终态、每条验收实际输出、Pi pane/tab 回收 `not_found`（含持锁 tab 关闭后的 `tab get` `not_found`）、PR 号、CI、merge、worktree/branch 清理、收尾锁审计输出（`mana-run-audit.py` 的 `CLEAN` 原文）与后续建议。

最终报告另设 `Attention` 段：从 `.mana/<run-id>/decisions.tsv` 引出需要人工注意的决策条目（如触碰授权边界、被否决的方案、留有疑义的自决）；无条目时写「无」。固定要求：本 run 内凡发生「编排者代 commit」（§3 第 2 步三步处置 (a)、工人已收尾）或「丢弃含语义改动的 diff」（(b) 仍要丢弃），各列一条，可从 `decisions.tsv` 的 `evidence` 列引用。

### run 后复盘（mistake class 强制化）

run 终态（全部 lane `landed|blocked|failed`）后做一次复盘，四个动作按序执行：

1. **挖类目**：读本 run 的 `state.decision_log`、`blockers`、`decisions.tsv` 与 Issue 评论；同一失误出现**两次及以上**（跨 run 或同 run）才算一个 mistake class（失误类目），只出现一次不算——避免把偶发当规则。可用 `bash ~/.omp/agent/skills/mana/scripts/mana-postmortem.sh <run-dir>` 从 state.json 抽 blockers/decision_log 逐条摘要、按 phase 计数并标出疑似重复关键词辅助判类，判定仍以人工为准。
2. **选层级**：每个 mistake class 按**最高可行**层级强制：`1 架构消除 → 2 类型/lint/CI → 3 测试行为 → 4 文档/agent 规则（最后）`；选中哪层就写明为什么更高一层不成立（无权限、属跨 run 基础设施等）。
3. **取证**：任何新增的强制手段（脚本/检查/测试）必须先在**一条真实历史错误**上失败一次，留下失败输出作为证据，本地与 CI 用同一命令；仅有文档改动视为不满足本条，必须标注「待有下一次真实错误时验证」。
4. **红线只上报**：复盘不得在本 run 内顺手改 `tier_grants`、`~/.omp/agent/skills/mana/scripts/mana-run-lock.py`、`~/.omp/agent/skills/mana/scripts/check-mana-grant-scope.py` 或其他 run 基础设施；触及这些一律写进 §5 `Attention` 上报 CTO。

复盘产出的新规则与强制手段回填 `AGENTS.md` 的「规则 ↔ 强制手段 ↔ 首次发现 run」对照表；规则已存在但无强制手段 = 重复发生，同一变更补齐强制手段或删规则。

## OMP 内置能力对照（不重造）

| mana 需求 | 采用能力 |
| --- | --- |
| 目标续航 | state.json + `~/.omp/agent/skills/mana/scripts/mana-heartbeat.sh` 心跳为唯一权威；OMP goal runtime 仅为便利层（暴露 goal tool 时 arm） |
| Pi lane dispatch | `herdr worktree create` + `herdr agent start --kind pi` |
| pig lane dispatch（可选线路） | 同 `herdr worktree create`；tab create 取 `.result.root_pane.pane_id`、带 `--env MANA_WORKER=1` 后 `herdr pane run <pane> pig -a`（herdr 无 pig kind，走 pane API，不用 named agent） |
| 工人线路与模型 | 不传 `--model` 顺势吃 pi 默认；`herdr agent get` → session jsonl 首条 `model_change` 回读取证写 `state.lanes[].model`；pig 取证扫 `~/.pig/agent/sessions` 最新一份（`agent_session` 恒为 null），同口径 |
| worktree 隔离 | Herdr worktree workspace / Git worktree |
| 工人打回、状态、确认 UI | `herdr agent prompt/get/read/wait/send-keys` |
| pig 打回、等待、needs_input | `herdr pane send-text`+`send-keys enter`（`agent prompt/send-keys` 对 pig 报 `agent_not_ready`）；wait 用 `--until working`/`--until done`（`--until idle` 不作完成信号）；needs_input 只认 `BLOCKED:`/`QUESTION:`/`RECOMMENDED:` 文本协议 |
| 工人不阻塞（提问/危险命令/审查门） | `MANA_WORKER=1`（pane `--env`）+ `extensions/pi/{mana-worker,safe-guard,precommit-review}.ts` |
| orchestrator 不阻塞（方案选择） | 技能规则自决 + `ask: {timeout: 30}` 兜底 |
| 工人回收 | `herdr tab close` + agent/pane/tab `not_found` 验证（pi/pig 两线路同一命令与判定） |
| 监督循环 | state.json + Herdr agent 状态 |
| 状态文件 | 持锁 shell 内用 canonical `~/.omp/agent/skills/mana/scripts/mana-state.py` 原子替换主仓 `.mana/<run-id>/state.json`，禁止直接 `write` 工具与临时脚本 |
| OMP 角色 | 当前 orchestrator；不用 OMP subagent 代替 Pi worker |

## 自检

每次 run 结束前断言：state.json 每个 lane status ∈ `reclaimed|blocked|failed|landed`；每个 landed lane 能给出授权范围、命中的 `tier_grant` 与其守卫命令输出、goal 终态、PR 号、tier 判定、验收命令输出、Pi pane 回收证据七者，否则 run 不算完成。
另断言：每条 lane 的 tab 创建命令含 `--env MANA_WORKER=1`、`herdr agent start` 命令**不含** `--model`、`state.lanes[].model` 记有 session 首条 `model_change` 实测线路；发生重派的 lane 能给出 `attempt`、`superseded_by_agent` 与旧 pane 回收双 `not_found` 证据；run 期间零人工确认 UI（若出现，state 里有对应 `blocker` 与原文）；每条 lane 的 dispatch 能给出启动后校验证据（dispatch 后 `herdr agent get <agent-name>` 曾成功返回具名 agent），半成功情形的处置（限一次自愈，或 `blocker` 上报）在 `decision_log`/`decisions.tsv` 里有记录，且该自愈未推进 `attempt`、未消耗 `max_rounds`；每轮工人 `BLOCKED:` 都有 `QUESTION:`/`RECOMMENDED:` 与 orchestrator 的自决记录；**run 结束断言无遗留的提交后自动格式化改动被静默丢弃**——凡出现提交后宿主工具自动改写的 lane，`decisions.tsv` 必有对应条目，其 `evidence` 含 `git diff --stat` 汇总行与代表性 hunk，且 `decision` 列写明归类读数（`git diff` 原文逐 hunk 读 + `git diff -w` 仅作辅助）与方案 C 处置（纯格式化 `git checkout --` 丢弃，或语义改动打回/代 commit），纯格式化被丢而 decisions.tsv 无条目即判 run 未完成。含 pig lane 时另断言：tab 创建命令含 `--env MANA_WORKER=1`（与 pi 同）、`herdr pane run` 命令**不含** `--model`、`state.lanes[].model` 记有 `~/.pig/agent/sessions` 最新会话首条 `model_change` 实测 `provider/modelId`、回收后 `agent get` 与 `pane get` 双 `not_found`。
收尾另断言：持锁 shell 所在 tab（`orchestrator_tab_id`）与每条 lane 的 tab（`lanes[].tab_id`）在 run 结束时均被 `herdr tab close` 关掉并 `herdr tab get` 报 `not_found`；`state.json` 的写盘全部经 canonical `mana-state.py`（无 `/tmp` 临时脚本、无直接 `write` 工具写 state）。
收尾另断言：`mana-run-audit.py <run_dir>` 输出 `verdict: CLEAN`（`flock: FREE` + `holder: none` + `fifo: 无`）原文进 §5 最终报告（如需写 state，必须重新取锁、写入、退出并再次审计）；只有 `pgrep` 结果、或锁文件被人为删改后才"看起来干净"，都不算证据。
