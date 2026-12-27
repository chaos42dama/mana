# omp 工人约定

## 启动与交付

本线路用 herdr-core `hc`，不是 mana 原线路的 herdr server `herdr`。`plan` 输出实际 argv，形式如下（`space` 必填以让 Alma 纳管；脚本本身把它作为可选字段）：

```text
hc run --json --bg --no-parent --outlive-parent --no-notify --name <lane-name> --cwd <worktree> --label run=<id> --label lane=<lane-id> --label attempt=<n> --label alma.omp.guard=1 --label herdr.space=<space-id> -- env ALMA_OMP_WORKER=1 ALMA_OMP_RUN_ID=<id> ALMA_OMP_LANE_ID=<lane-id> ALMA_OMP_ATTEMPT=<n> ALMA_OMP_LANE_ALLOW_PATHS=<csv> ALMA_OMP_ALLOW_BASH=<0|1> ALMA_OMP_GUARD_RECEIPT=<run-dir>/guard-receipt.json ALMA_OMP_GUARD_PATH=<guard.ts> ALMA_OMP_RUN_DIR=<run-dir> ALMA_OMP_EXTRA_READ_PATHS=<run-dir> ALMA_OMP_LANE_EVENTS_PATH=<run-dir>/lane.events.jsonl omp --trusted-extension=<guard.ts> --session-dir=<run-dir>/session --max-time=<秒> --no-skills --no-rules --no-context-files
```

后三个禁用 flag 对应 spec 默认值，明确开启时不加；extra flags 只能来自编排器白名单。`--max-time` 是由 `max_wall_minutes` 换算的墙钟秒数并交给 omp 执行，真实超时行为未验证；本编排器没有独立的成本预算或超时守护。加 `herdr.space` 后 Alma 可用 `alma herdr chats` 纳管该 pane。不要带 `--auto-approve` 或 `--yolo`。

派发预期通过 `--trusted-extension` 加载守卫。receipt 校验 schema、守卫哈希、lane/run/attempt、pid、cwd、路径白名单和 argv，失败回收，全部匹配才投 brief。可用 `--require-session-start` 加验 session_start；即便看到 session_start 也不能证明 tool_call 拦截，事件日志是进一步证据。**真实 omp 的加载、事件拦截和 receipt 闸门均未验证**，不得假定这些保护有效。

工人最终以行首 `DONE:` 或 `BLOCKED:` 交付，BLOCKED 包含 `QUESTION:` 与 `RECOMMENDED:`；具体字段由生成的 brief 决定。DONE 是 claim；编排者复核独立 worktree、干净状态、祖先关系、spec/acceptance 哈希并复跑 acceptance，再绑定 head_sha。bash 关闭时工人无法提交，脏树无法 verify。bash 开启后的拒绝表非沙箱、路径只做词法检查并受符号链接影响，run_dir 同 uid 下可被改写，acceptance 是以编排者身份执行的工人代码，登录 shell 可重新引入环境变量且没有网络隔离。

## 恢复、授权与版本

Alma 的 sleep/wake 机制与 omp session 目录可用于会话管理，但本原型没有实现或验证自动恢复。空会话 resume 报 `Session not found` 的原因尚未取证，不能称为假象，也不能推定可恢复；先检查 pane、session 与输出证据，不重复投递。

Alma 原生 new 固定带 `--auto-approve`，本 hc 线路不主动加该 flag；Alma 配置的 `ask.timeout=30` 的具体语义未验证，不依赖它作为授权或超时保护。审批由 DAMA 作出，超范围上报 BLOCKED。

| 观测时间 | 组件 | 版本或证据 | 状态 |
| --- | --- | --- | --- |
| 2026-12-27 | omp | `omp/19.8.14`；旧计划写 19.8.9，已漂移 | 已观测；升级后重验 flags 与扩展 |
| 2026-12-27 | 扩展 API 对照 | 本机 `@oh-my-pi/pi-coding-agent@17.4.2` 源码 | 对照已做，omp 内置版本未提取，运行时兼容未验证 |
| 2026-12-27 | pstack | 0.15.51，上游 commit `3f7f415a493a0d5d42c8a178469f0146e8e7f6a1` | 已锁定，非运行时依赖 |
