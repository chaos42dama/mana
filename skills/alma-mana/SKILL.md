---
name: alma-mana
description: Use for long-running engineering tasks requiring autonomous multi-round work, Alma orchestration of omp lanes, or pstack-inspired planning and verification. Trigger on alma-mana, Alma mana workflow, pstack methodology, long-running engineering lanes, or autonomous engineering orchestration.
description-zh: 工程类长程任务、需要自主多回合推进或 pstack 方法论时，使用 Alma 编排 mana 工作流与 omp 工人；触发词包括 alma-mana、Alma mana 工作流、pstack、长程工程、多轮自主编排。
allowed-tools:
  - Bash
  - Read
  - Write
  - Edit
  - Glob
  - Grep
---

# Alma mana

面向需要自主推进多个回合、可验收工程任务，以及希望借鉴 pstack 方法论的工作。Alma 是编排者：澄清目标和授权、拆 lane、记录决策、独立复跑验收并向 DAMA 报告；omp 只负责给定 worktree 和授权范围内的一条 lane。采用 `hc` / `alma herdr` 控制 Alma 的 herdr-core pane，不用现有 mana 的 herdr server CLI。

先读 [工作流与验证状态](../../../docs/alma-pstack.md)（从本技能目录解析时，仓库链接为 `/opt/src/41490/mana/docs/alma-pstack.md`），再读 [omp 工人约定](references/omp-worker.md)、[pstack 映射](references/pstack-map.md)和[触发说明](references/triggering.md)。当前只是离线验证的原型：真实 omp 可能未加载或未执行守卫；未经单独授权和真实端到端验证不得视为可靠的安全边界。

## 流程

1. **intake → lane spec**：确定目标、边界、验收命令、独立 worktree 与非受保护分支，参照 `/opt/src/41490/mana/docs/alma-omp-lane.example.json` 建立 spec；填写 `space` 为 Alma 的 space ID 以纳管 pane，run_dir 放在 worktree 之外。限定可写路径；明确时间和 bash 授权。默认关闭 skills、rules、context files 与 bash。
2. **brief → plan → preflight**：`python3 /opt/src/41490/mana/scripts/alma_omp_lane.py brief --lane <lane.json>`；用 `plan --lane <lane.json> --run-dir <run-dir>` 检查完整 argv，再以相同参数运行 `preflight`。失败即停止，不绕过。
3. **dispatch**：只有任务授权允许派发且预检通过后，执行 `dispatch --lane <lane.json> --run-dir <run-dir> --owner alma --execute`。receipt 校验未通过会回收；它本身不证明 tool_call 拦截有效。
4. **harvest → verify**：以 `harvest --run-dir <run-dir> --owner alma` 读完整屏幕、只认行首 `DONE:` / `BLOCKED:`；DONE 是待验收声明。Alma 用 `verify --run-dir <run-dir> --owner alma` 复跑 acceptance、检查洁净工作树并绑定 head_sha。需要判断时先读屏和状态，不能凭静默时间判断卡死。
5. **reclaim → audit**：`reclaim --run-dir <run-dir> --owner alma` 后运行 `audit --run-dir <run-dir>`；只有明确 not_found 才算 pane 回收。用 `show --run-dir <run-dir>` 查看状态并报告证据及未决事项。

失败不降级放行；退出码 2 是失败，73 是 owner 锁冲突。`hc send` 返回 started=null 时保留 pane、先取证，不重复投递；读取 incomplete 不判交付。重试递增 attempt，逐字带上 previous 的状态行、失败验收输出和 head_sha 或 dirty_status；上一 pane 未回收不得重派。无自动退避或多 lane 调度。

编排器不做 landing、push、merge、PR 或对外发消息；审批和最终落地由 DAMA 决定。工人 BLOCKED 时报告问题和建议，不自行扩权。不要把守卫当 OS 沙箱：bash 及符号链接等限制见工作流文档。

## Alma 触发

在 Alma 对话直接说「使用 alma-mana，按 pstack 方法编排这个工程长任务，先做 intake 和 preflight」；匹配 description 可能触发自动发现，也可明确要求读取此 SKILL.md。`alma skill list` 可核对是否安装；CLI 帮助没有声明 skill 斜杠命令，不要假定存在 `/alma-mana`。`alma plan` review gate 目前未接通，具体见 references/triggering.md。
