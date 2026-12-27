# Alma 专用 mana 工作流（实验原型）

入口：[alma-mana skill](../skills/alma-mana/SKILL.md)；[触发说明](../skills/alma-mana/references/triggering.md)；[工人约定](../skills/alma-mana/references/omp-worker.md)；[pstack 映射](../skills/alma-mana/references/pstack-map.md)；[lane 示例](alma-omp-lane.example.json)；[vendor 及排除清单](../vendor/pstack/VENDOR.md)。

Alma 负责 intake、lane spec、独立验收与证据；omp 工人只完成所授权的单条 lane，控制面是 herdr-core `hc` / `alma herdr`。该线路借鉴 mana 的单 owner、三段式 brief、DONE 是 claim、head_sha 绑定与回收，借鉴 pstack 的架构、变更影响、TDD 和决策记录；与现有 mana 通过 herdr server 调度 pi 工人的生产线路独立。编排器不做 push、merge、PR 或消息发送，审批由 DAMA 做。

```text
intake → lane spec → brief/plan → preflight → dispatch → harvest → verify → reclaim → audit
```

入口 `scripts/alma_omp_lane.py`；守卫 `extensions/omp/alma-omp-guard.ts`。lane 必须在独立 git worktree 和非受保护分支，run_dir 位于 worktree 外。计划和预检先行；派发是明确的 `dispatch ... --execute`。填 `space` 才产生 `herdr.space` 标签供 Alma 纳管（脚本不强制）。失败不降级，receipt 不匹配拒绝投递并回收；send started=null 保留 pane 并先取证，禁止重复投递。只接受行首 DONE/BLOCKED，读屏 incomplete 不判交付；verify 独立重跑 acceptance、拒绝脏树并绑定 head_sha；reclaim 只认明确 not_found。重试递增 attempt、逐字携带 previous，先回收上一 pane。当前单 lane、无自动退避或并发调度。

## 验证边界

已实测（2026-12-27，真实 omp `19.8.14` + 真实 hc，非替身）：

- **三条真实 lane 跑通**。① bash 关闭：守卫拦下工人一条 `bash` 调用（`lane.events.jsonl` 里有 `tool_call` 无 `tool_result`）；工人交付首版被判 `unparsed`（模型把字段写成「标签独占一行 + 括号补充说明」，与解析器预期不符）→ 修解析器与 brief 契约后复跑：`verdict=done`，`changed_files` / `checks` 均抽到值；工作树脏 → `verify` 复跑 acceptance `rc=0` 但**拒绝绑定 `head_sha`**，明确记为 claim。② bash 开启：工人提交后工作树洁净 → `verify` 绑定 `head_sha=453fbf7e…`，两条 acceptance `rc=0`。③ 全程 `reclaim` 后 `audit` = `CLEAN`，无残留 pane。
- **守卫真实加载**：receipt（schema `alma-omp-guard/1`）写出且 `session_start_seen=true`；`lane.events.jsonl` 逐条记录 `tool_call` / `tool_result`，说明 `tool_call` 拦截路径在真实 omp 上确实触发（不再只是"模块被加载"）。
- 离线：fake-hc / fake-omp 替身测试 78 项全绿；守卫纯函数自检 78 条 `ok`。
- 真实 hc 命令形状的只读帮助核对；omp `19.8.14` flag 帮助；`<cwd>/.omp/skills/<name>/SKILL.md` 的最小发现样本。`--skill`、`--plugin-dir`、`.pi/skills` 未让 pstack 出现在模型可见列表，不能据此断言加载失败。旧计划中的 omp 19.8.9 已漂移。

**未验证**：多回合长程续跑（有真实回合时 `sleep/wake` + `omp --resume` 能否恢复；空会话 `Session not found` 的成因仍未取证）；`--max-time` 的执行语义；配置 `ask.timeout=30` 的语义；`alma plan` review gate 接通；OS 级隔离与 acceptance 隔离；omp 内置 pi-coding-agent 版本未提取。交付字段解析对 TUI 残留用启发式过滤（含 4 个以上连续 `-` 的命令可能被误判为界面残留）；解析基于「最后一条状态行之后的全部行」，若工人在 DONE 之后又回显 brief，理论上会有字段被并入。Alma skill 被列出也不证明模型一定自动选择或工人能运行。

守卫是启发式防线，不是安全沙箱：启用 bash 可通过解释器等间接执行，词法路径检查不解析 symlink；同 uid 工人可能改 run_dir 和 state。acceptance 以编排者身份执行工人代码，默认环境白名单无法阻止登录 shell profile 注入，网络也未隔离。bash 关闭的工人无法提交，脏树无法 verify。以上限制不得用 receipt 自检结果掩盖。

待完成：多回合长程续跑与 `resume` 取证、`--max-time` 与 `ask.timeout` 语义、OS 级隔离、run_dir 外部完整性锚、acceptance 隔离、版本兼容性、Alma plan 审批绑定、多 lane 调度。landing 始终不由本编排器做。

## 离线验证

在仓根执行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s checks -p 'test_alma_omp_lane.py'
ALMA_OMP_GUARD_SELFTEST=1 bun extensions/omp/alma-omp-guard.ts
```

测试创建临时仓库和 fake 进程，不调用模型或真实 pane；自检只覆盖守卫纯函数，均不能替代端到端证据。
