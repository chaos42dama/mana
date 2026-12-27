# pstack → Alma / omp 映射

本项目借鉴而非运行完整 pstack。上游为 cursor/plugins 的 `pstack/`，锁定 `3f7f415a493a0d5d42c8a178469f0146e8e7f6a1`（2026-12-24）、0.15.51、MIT，Copyright (c) 2026 Lauren Tan。原文与许可、逐项选取及排除清单见 [VENDOR.md](../../../vendor/pstack/VENDOR.md)。锁定树实际 60 个 skill / 24 个 `principle-*`，与历史记录 66 / 30 不一致；以锁定树为准。

| 上游 skill | Alma 侧用途 | omp 侧 |
| --- | --- | --- |
| architect | 拆分前比较结构和模块边界 | 仅参考，不自动注入 |
| blast-radius | 派发与验收前识别影响并实证 | 仅参考 |
| tdd | 对合适的低成本 bug 用行为回归 | 仅参考 |
| show-me-your-work | 记录可复核的决策、证据和结果 | 仅参考；本编排器有自己的 decisions.jsonl |

排除全集及逐项理由见 VENDOR.md，特别是 24 个 `principle-*`：同现有工程和 lane 规则重复，逐个安装会扩张指令面；`principle-never-block-on-the-human` 还可能和 DAMA 审批边界冲突。Cursor agents、benny automation、UI、语言专项、安装器与并行 swarm 都不属于当前核心集。

上游保留的 `disable-model-invocation: true` 表示按该宿主约定仅供斜杠命令，去掉才允许模型自动触发；这不是对 Alma 或 omp 支持该字段、或斜杠命令可用的验证。不要为自动化而直接移除字段；先确认宿主语义、授权和命名冲突。改名也可能撞名：现装的 `swarm` 实际是 Alma 的 `alma-swarm`，不等于 pstack swarm。

上游包含 Cursor 专属的命令、工具、agent 与路径等依赖，不能把指令原封不动视为 omp 可执行约定；参考锁定上游 `harness/pstack/claude-code/` 的适配表示例，逐项映射后再验。omp 项目级发现路径 `<cwd>/.omp/skills/<name>/SKILL.md` 的最小样本已实测；`--skill`、`--plugin-dir`、`.pi/skills` 实测均未使 pstack skill 出现在模型可见列表，但未出现不等于加载失败。当前编排默认 `--no-skills`，vendor 目录也不会自动装入工人。

重新同步按 VENDOR.md：核对上游锁和版本、经另行授权更新上游镜像、比对全量清单及 Cursor 依赖、原样同步所选技能和 MIT LICENSE、更新映射后离线回归；本次未联网。
