# pstack 参考副本

上游 cursor/plugins 的 `pstack/`，锁定 commit `3f7f415a493a0d5d42c8a178469f0146e8e7f6a1`（2026-12-24），版本 0.15.51。MIT，Copyright (c) 2026 Lauren Tan；完整许可见 [LICENSE](LICENSE)。原文件保留上游 frontmatter 与配套文件，只供阅读参考，不自动安装或注入 omp。

选入：`architect`（架构方案）、`blast-radius`（变更影响）、`tdd`（低成本回归）、`show-me-your-work`（多回合决策证据，包括脚本与模板）。

以下逐项列出锁定提交中未选的 56 个 skill，原因按每项说明；其中 24 个 principle 的共同原因是单独安装会扩张默认指令面，和本项目现有约定重复，且本次只引入四个直接服务编排与验收的入口。

- `arena`：多方案竞赛不属于单 lane 原型。
- `automate-me`：自动化生成超出编排验收范围。
- `benchmark-checklist`：性能基准并非通用验收要求。
- `bro`：个人化交互不属于工人契约。
- `correct`：纠正交互方式不属于核心编排。
- `create-formal-verification-skill`：形式验证技能生成超范围。
- `create-verification-skill`：生成专门验收技能超范围。
- `figure-it-out`：通用调查与现有 intake 重叠。
- `how`：通用说明与本工作流重叠。
- `in-your-own-words`：复述交互非核心。
- `interrogate`：访谈交互非本次核心。
- `ketchup`：状态回顾由 harvest/show 承担。
- `ketchup-video`：视频状态回顾超范围。
- `maintain-formal-verification-skill`：形式验证维护超范围。
- `maintain-verification-skill`：验收技能维护超范围。
- `make-bot-ui`：UI 专项超范围。
- `no-comments`：注释风格不是通用约束。
- `no-prose`：输出风格不是通用约束。
- `poteto-help`：依赖 poteto 工作流。
- `poteto-mode`：依赖 poteto 工作流。
- `principle-attack-the-premise`：原则集，质疑前提由 intake 覆盖。
- `principle-boundary-discipline`：原则集，边界由 lane spec 覆盖。
- `principle-build-the-lever`：原则集，不增加独立自动指令。
- `principle-encode-lessons-in-structure`：原则集，仓内已有检查登记约定。
- `principle-exhaust-the-design-space`：原则集，architect 已覆盖方案探索。
- `principle-experience-first`：原则集，体验设计非通用 lane 必需。
- `principle-explain-the-number`：原则集，数值专项非通用 lane 必需。
- `principle-fix-root-causes`：原则集，工程调试已有惯例。
- `principle-foundational-thinking`：原则集，architect 已覆盖。
- `principle-guard-the-context-window`：原则集，非独立编排入口。
- `principle-laziness-protocol`：原则集，不引入额外全局行为。
- `principle-make-operations-idempotent`：原则集，重投语义由编排器定义。
- `principle-migrate-callers-then-delete-legacy-apis`：原则集，API 迁移专项。
- `principle-minimize-reader-load`：原则集，文案约定已有。
- `principle-model-the-domain`：原则集，architect 已覆盖。
- `principle-never-block-on-the-human`：原则集，与 DAMA 审批边界可能冲突。
- `principle-outcome-oriented-execution`：原则集，验收契约已覆盖。
- `principle-prove-it-works`：原则集，verify 已覆盖。
- `principle-redesign-from-first-principles`：原则集，重设计非默认要求。
- `principle-separate-before-serializing-shared-state`：原则集，共享状态设计专项。
- `principle-sequence-verifiable-units`：原则集，lane 切分已覆盖。
- `principle-subtract-before-you-add`：原则集，不施加通用方案偏好。
- `principle-test-behavior-not-implementation`：原则集，tdd 参考已覆盖。
- `principle-type-system-discipline`：原则集，类型系统专项。
- `recall`：记忆机制依赖宿主，非核心。
- `reflect`：复盘由 Alma 负责。
- `reframe`：通用重构问题方法非核心。
- `setup-pstack`：Cursor 插件安装不适用 Alma/omp。
- `sharpen`：通用提示优化非核心。
- `statechart`：状态机专项设计非通用 lane 必需。
- `swarm`：并行 agent 编排与单 lane 原型不符，且与 Alma 的 alma-swarm 撞名。
- `teach`：教学交互非核心。
- `technical-writing`：文档写作专项非核心。
- `typescript-best-practices`：语言专项非核心。
- `unslop`：文风专项非核心。
- `why`：通用解释交互非核心。

同时排除上游两个 agents `comment-sicko.md`、`poteto-agent.md`（Cursor agent 宿主及个人化工作流），automation `benny/`（自动化运行与外部依赖超范围），以及 assets、其余 docs 和 harness（依赖 Cursor 或作为背景文档，未适配执行）。harness 适配表仍可在锁定上游 `harness/pstack/claude-code/` 参照。

核对口径：锁定提交的 `git ls-tree HEAD:pstack/skills` 实际有 60 项、其中 24 项 `principle-*`；与先前提供的 66 / 30 数字不一致，本清单以该提交实际树为准。不要凭缺失的六个名字虚构排除项。

## 重新同步（需另行授权网络）

1. 在上游镜像检查 `git rev-parse HEAD` 与 `pstack/plugin.json` 版本；另行授权后按上游锁文件执行 fetch/checkout 和 sparse-checkout。不要自动联网。
2. `git ls-tree --name-only <commit>:pstack/skills` 比较全部名称，逐项更新选入与排除理由；对照 `harness/pstack/claude-code/` 核查 Cursor 命令、agent、工具和路径依赖。
3. 原样复制选中技能的全部依赖与 LICENSE，保留署名和 frontmatter；审查差异，更新版本、commit、映射及验证状态，重跑离线测试。任何移除 `disable-model-invocation` 或重命名均需单独审查，不视为已在 omp 验证。
