# 在 Alma 中触发

个人 skill 正本为 `/opt/src/41490/mana/skills/alma-mana/SKILL.md`，经 `~/.config/alma/skills/alma-mana` 链接发现。Alma 会依据 skill 的 name / description 选择是否自动加载；关键词包括 `alma-mana`、Alma mana 工作流、pstack、长程工程、多轮自主编排、long-running engineering lanes。自然语言匹配并非强制执行保证。显式请求：

> 使用 alma-mana，按 pstack 方法编排这个工程长任务；先完成 intake、lane spec 和 preflight，再报告验收与待审批事项。

命令行核对：

```bash
alma skill --help
alma skill list
```

本机 help 列出 `create <name> --file <f|->`、`list`、`search <query>`、`find <query>`、`install <source>`、`update`、`uninstall <name>`；没有声明斜杠命令执行子命令。不要把 `/alma-mana` 当成已验证入口。可用命令行人工读取 skill 并交给 Alma 对话，或直接在 Alma 对话明确要求使用。单条只读示例：

```bash
cat /opt/src/41490/mana/skills/alma-mana/SKILL.md
```

这条 `cat` 仅展示指令，不会触发模型或启动工人。也可以人工向已有的另一条 Alma 对话发送任务（会运行模型；需替换线程 ID，明确授权后由人执行，本次未执行）：

```bash
alma thread send <thread-id> '使用 alma-mana，按 pstack 方法编排这个工程长任务；先完成 intake、lane spec 和 preflight。'
```

脚本的只读命令示例（将路径替换为实际 lane 和 run 目录）：

```bash
python3 /opt/src/41490/mana/scripts/alma_omp_lane.py plan --lane /absolute/path/lane.json --run-dir /absolute/path/run
```

`alma plan` review gate **当前未接通**。待办：定义 Alma plan 的审批结果与 lane spec、head_sha 和 DAMA 授权之间的持久化绑定与失效规则，测试拒绝/过期/重试；在完成前只把 plan 作为人工审阅材料，不能声称 gate 已生效。
