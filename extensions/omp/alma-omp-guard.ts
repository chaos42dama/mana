/**
 * alma-omp-guard.ts — Alma 派发的 omp 工人守卫（omp 受信扩展）
 *
 * 用法（由 orchestrator 以绝对路径挂载，omp 侧加载失败即致命）：
 *   omp --trusted-extension /abs/path/alma-omp-guard.ts ...
 *
 * 与 mana 的关系：语义取自 /opt/src/41490/mana 的 extensions/pi/mana-worker.ts 与
 * extensions/pi/safe-guard.ts，但按 omp 的工具面与 fail-closed 要求重写：
 *   - mana 工人模式「危险 bash 只告警」；本守卫默认**禁用 bash**（ALMA_OMP_ALLOW_BASH!=1 即全拦），
 *     开启后仍按拒绝表硬拦，且拒绝表只是启发式，不是沙箱（见 README「局限」）。
 *   - mana 工人模式对非白名单工具放行；本守卫**默认拒绝**，只有 ALLOWED_TOOLS 内的工具可用。
 *   - mana 依赖 pane 输出确认 env 生效；本守卫在**扩展激活时**写 receipt 文件，
 *     orchestrator 在投递 brief 之前必须验到 receipt，否则 kill + 失败（fail closed）。
 *   - 未进入工人模式（env 不全）时**抛错**而不是静默放行：守卫被挂载却没生效属配置错误。
 *
 * 事实边界（见 README「验证状态」）：
 *   - hook 名与返回结构已对照本机 ~/.bun/install/global/node_modules/@oh-my-pi/pi-coding-agent@17.4.2
 *     的 src/extensibility/{shared-events,extensions/types}.ts 逐项核对：on("tool_call"|"tool_result"|
 *     "session_start")、ToolCallEvent{toolName,input}、ToolCallEventResult{block,reason}、
 *     ToolResultEvent{toolName,input,content,isError}、ToolResultEventResult{content}、ExtensionContext.cwd、
 *     ExtensionUIContext.notify 全部存在且形状一致。
 *   - 本机 omp 二进制（omp/19.8.14）内含 tool_call / tool_result / session_start / trusted-extension /
 *     ExtensionAPI 字符串，说明它打包了同一套扩展子系统；但**内置版本号未能提取**，因此
 *     「omp 19.8.14 运行时确实按 17.4.2 的契约调用本守卫」仍是未验证项。
 *   - 工具输入形状同样来自 17.4.2 源码：read 的 path 可为 URL / 内部 URI（memory://、skill://、agent://…），
 *     grep / glob / ast_grep 的 path 支持分号分隔多路径，edit 的 op 支持 rename，bash 可注入 env。
 *     本守卫据此把所有承载路径的键（含数组、嵌套对象）都纳入判定，并拒绝一切 scheme:// 目标。
 *   - 本文件的自检只覆盖纯函数逻辑，不证明真实 omp 会加载它、也不证明 hook 真的会触发。
 */

import { createHash } from "node:crypto";
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const GUARD_SCHEMA = "alma-omp-guard/1";
export const GUARD_VERSION = "0.2.0";

/** 默认拒绝表里的唯一放行集；任何不在其中的工具（含 MCP / 扩展注册工具）一律拦。 */
export const ALLOWED_TOOLS = ["read", "grep", "glob", "ast_grep", "write", "edit", "bash", "todo"] as const;
export const READ_TOOLS = ["read", "grep", "glob", "ast_grep"];
export const MUTATING_TOOLS = ["write", "edit"];
export const INTERACTIVE_TOOLS = ["ask", "ask_question", "question", "questionnaire", "askuserquestion"];

/** write/edit 目标与 bash 命令里出现即拦的受保护片段。 */
export const PROTECTED_TOKENS = [".env", ".ssh/", "id_rsa", ".git/", ".omp/", ".alma/", "node_modules/"];

/**
 * input 里可能承载路径的键（大小写不敏感）。任何层级、数组元素都算：
 * 17.4.2 的 edit 会带 `rename` 与 hashline 派生的 `path`/`paths`，grep/glob/ast_grep 的 `path`
 * 还支持分号分隔的多路径。只看第一个 `path` 键会被绕过，所以这里全量收集后逐个判定。
 */
export const PATH_KEYS = [
	"path",
	"paths",
	"file",
	"files",
	"file_path",
	"filepath",
	"cwd",
	"dir",
	"directory",
	"rename",
	"target",
	"dest",
	"destination",
	"to",
	"from",
	"new_path",
	"newpath",
	"old_path",
	"oldpath",
	"include",
	"exclude",
	"glob",
	"root",
	"base",
	"out",
	"output",
] as const;
const PATH_KEY_SET = new Set<string>(PATH_KEYS as readonly string[]);

/** scheme:// 形式的目标（http(s) URL、memory://、skill://、agent://、xd:// …）一律拦。 */
export const URI_RE = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//;

export const REFLEX_WARN_THRESHOLD = 3;
export const REFLEX_STALL_THRESHOLD = 6;

export const SELF_DECIDE_INSTRUCTION =
	"ALMA-OMP 工人守卫：本 lane 没有人类可回答，提问工具已禁用。请自行决策并继续：" +
	"有 recommended 标记就选它，否则选你评估最优的首项，并把决策写进最终交付的『决策』段。" +
	"只有决策超出本 lane 授权范围时，才以 BLOCKED: 结尾并紧跟 QUESTION: 与 RECOMMENDED: 两行。";

export const DEFAULT_DENY_INSTRUCTION =
	"ALMA-OMP 工人守卫：该工具不在本 lane 的放行清单内（只允许 read/grep/glob/ast_grep/write/edit/bash/todo）。" +
	"请改用放行清单内的工具完成；若确实必须使用该工具，以 BLOCKED: + QUESTION: + RECOMMENDED: 上报编排者。";

export const BASH_DISABLED_INSTRUCTION =
	"ALMA-OMP 工人守卫：本 lane 未开启 bash（ALMA_OMP_ALLOW_BASH!=1）。" +
	"请只做读与授权范围内的写，把需要执行的命令写进交付的 checks 段交给编排者复跑；" +
	"若必须执行命令才能完成，以 BLOCKED: + QUESTION: + RECOMMENDED: 上报。";

export const REFLEX_PROMPT_INJECTION =
	"【ALMA-OMP 反射监察】检测到连续 3 次工具报错/重复失败；请立即停止原样重试，先分析根因或换路径；" +
	"若属环境/授权阻断，请直接按协议输出 BLOCKED: + QUESTION: + RECOMMENDED:";

export const STALLED_LOOP_INSTRUCTION =
	"【ALMA-OMP 反射监察 · stalled_loop】连续 6 次工具报错且无进展，本 lane 已触发断路器；" +
	"请立即停止重试并按协议输出 BLOCKED: + QUESTION: + RECOMMENDED: 交由编排者处置。";

/** bash 拒绝表：命中即拦。启发式，非沙箱；漏网即已知局限。 */
export const BASH_DENY_PATTERNS: Array<{ id: string; re: RegExp; why: string }> = [
	{ id: "vcs-publish", re: /\bgit\s+(push|remote|fetch|pull|clone)\b/i, why: "工人不得触远端" },
	{ id: "vcs-destroy", re: /\bgit\s+(reset\s+--hard|clean\b|checkout\s+--\s+\.|restore\s+\.)/i, why: "禁止丢弃现场" },
	{ id: "forge-cli", re: /(^|[\s;&|(])(gh|fj|glab|hub)\s/i, why: "工人不得发 PR/评论/外部消息" },
	{ id: "alma-cli", re: /(^|[\s;&|(])alma(\s|$)/i, why: "工人不得调用 Alma（发消息/派发/改配置）" },
	{ id: "control-plane", re: /(^|[\s;&|(])(hc|herdr)(\s|$)/i, why: "工人不得操纵 pane 控制面" },
	{
		id: "nested-agent",
		re: /(^|[\s;&|(])(omp|pi|pig|claude|codex|opencode|amp|cursor|aider)(\s|$)/i,
		why: "禁止嵌套编码 agent（会绕过本守卫）",
	},
	{ id: "network", re: /(^|[\s;&|(])(curl|wget|nc|ncat|netcat|ssh|scp|sftp|rsync|ftp|telnet|osascript)(\s|$)/i, why: "禁止网络与外部通道" },
	{ id: "privilege", re: /(^|[\s;&|(])(sudo|su|doas)(\s|$)|\bchmod\s+777\b|\bchown\b/i, why: "禁止提权" },
	{
		id: "system-config",
		re: /(^|[\s;&|(])(launchctl|crontab|systemsetup|dscl)(\s|$)|\bdefaults\s+(write|delete)\b/i,
		why: "禁止改系统/计划任务配置",
	},
	{ id: "process-kill", re: /(^|[\s;&|(])(kill|pkill|killall)(\s|$)/i, why: "禁止杀进程（含编排者与其它 pane）" },
	{ id: "rm-force", re: /(^|[\s;&|(])rm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s|--recursive\b|--force\b)/i, why: "禁止递归/强制删除" },
	{ id: "disk", re: /\bmkfs\b|\bdd\s+if=|>\s*\/dev\//i, why: "禁止破坏性磁盘操作" },
	{ id: "package-publish", re: /\b(npm|pnpm|yarn|bun)\s+publish\b|\btwine\b|\bcargo\s+publish\b/i, why: "禁止发布产物" },
	{ id: "find-delete", re: /\bfind\b[^|;&]*\s-(delete|exec\s+rm)\b/i, why: "禁止 find 删除/代删" },
	{ id: "redirect-escape", re: />>?\s*(\/|~|\.\.)/, why: "禁止向 cwd 之外重定向写入" },
];

export interface GuardEnv {
	worker: boolean;
	receiptPath: string;
	allowPaths: string[];
	allowBash: boolean;
	laneId: string;
	runId: string;
	attempt: number;
	extraReadPaths: string[];
	eventsPath?: string;
	guardPath?: string;
	runDir?: string;
}

export interface ReflexState {
	consecutiveErrors: number;
	lastFailSig: string;
	sameSigErrors: number;
	stalledLoop: boolean;
}

export function createReflexState(): ReflexState {
	return { consecutiveErrors: 0, lastFailSig: "", sameSigErrors: 0, stalledLoop: false };
}

function requireNonEmpty(env: NodeJS.ProcessEnv, key: string): string {
	const value = (env[key] ?? "").trim();
	if (!value) throw new Error(`alma-omp-guard: 缺少必需环境变量 ${key}（fail closed）`);
	return value;
}

/** 解析并校验工人模式环境；任何缺项都抛错（omp 侧受信扩展加载失败即致命）。 */
export function readGuardEnv(env: NodeJS.ProcessEnv = process.env): GuardEnv {
	if (env.ALMA_OMP_WORKER !== "1") {
		throw new Error("alma-omp-guard: ALMA_OMP_WORKER!=1，守卫未进入工人模式（fail closed）");
	}
	const receiptPath = requireNonEmpty(env, "ALMA_OMP_GUARD_RECEIPT");
	if (!path.isAbsolute(receiptPath)) {
		throw new Error(`alma-omp-guard: ALMA_OMP_GUARD_RECEIPT 必须是绝对路径：${receiptPath}`);
	}
	const allowPaths = parseAllowPaths(env.ALMA_OMP_LANE_ALLOW_PATHS);
	if (allowPaths.length === 0) {
		throw new Error("alma-omp-guard: ALMA_OMP_LANE_ALLOW_PATHS 为空，工人将无法写入（fail closed）");
	}
	const attemptRaw = requireNonEmpty(env, "ALMA_OMP_ATTEMPT");
	const attempt = Number(attemptRaw);
	if (!Number.isInteger(attempt) || attempt < 1) {
		throw new Error(`alma-omp-guard: ALMA_OMP_ATTEMPT 必须是 >=1 的整数：${attemptRaw}`);
	}
	const extraReadPaths = parseAllowPaths(env.ALMA_OMP_EXTRA_READ_PATHS).map(p => path.resolve(p));
	return {
		worker: true,
		receiptPath,
		allowPaths,
		allowBash: env.ALMA_OMP_ALLOW_BASH === "1",
		laneId: requireNonEmpty(env, "ALMA_OMP_LANE_ID"),
		runId: requireNonEmpty(env, "ALMA_OMP_RUN_ID"),
		attempt,
		extraReadPaths,
		eventsPath: env.ALMA_OMP_LANE_EVENTS_PATH?.trim() || undefined,
		guardPath: env.ALMA_OMP_GUARD_PATH?.trim() || undefined,
		runDir: env.ALMA_OMP_RUN_DIR?.trim() || undefined,
	};
}

export function parseAllowPaths(raw?: string): string[] {
	if (!raw) return [];
	return String(raw)
		.split(",")
		.map(s => s.trim().replace(/^\.\//, ""))
		.filter(Boolean);
}

function globToRegExp(glob: string): RegExp {
	let re = "^";
	for (let i = 0; i < glob.length; i++) {
		const c = glob[i];
		if (c === "*") {
			re += ".*";
			if (glob[i + 1] === "*") i++;
		} else if (c === "?") {
			re += ".";
		} else if ("+()^$.{}[]|\\".includes(c)) {
			re += "\\" + c;
		} else {
			re += c;
		}
	}
	return new RegExp(re + "$");
}

/** 与 mana 的 matchesAllowPattern 同语义：`dir/` 前缀、`dir/**` 子树、其余按 glob。 */
export function matchesAllowPattern(relPath: string, pattern: string): boolean {
	const cleanRel = relPath.replace(/^\.\//, "");
	const cleanPat = pattern.replace(/^\.\//, "");
	if (!cleanPat) return false;
	if (cleanPat.endsWith("/")) {
		return cleanRel === cleanPat.slice(0, -1) || cleanRel.startsWith(cleanPat);
	}
	if (cleanPat.endsWith("/**")) {
		const prefix = cleanPat.slice(0, -2);
		return cleanRel === cleanPat.slice(0, -3) || cleanRel.startsWith(prefix);
	}
	return globToRegExp(cleanPat).test(cleanRel);
}

export function resolveTarget(target: string, cwd: string): { abs: string; rel: string; inside: boolean } {
	const base = cwd || process.cwd();
	const abs = path.resolve(base, target);
	const rel = path.relative(base, abs).split(path.sep).join("/");
	const inside = rel !== ".." && !rel.startsWith("../") && !path.isAbsolute(rel);
	return { abs, rel, inside };
}

function inputPath(input: Record<string, unknown> | undefined): string {
	if (!input) return "";
	for (const key of ["path", "file_path", "filePath", "cwd", "dir", "directory"]) {
		const value = input[key];
		if (typeof value === "string" && value.trim()) return value.trim();
	}
	return "";
}

/** 递归收集 input 里所有承载路径的字符串（键名在 PATH_KEYS 内；任意深度、数组元素都算）。 */
export function collectPathCandidates(input: unknown, key?: string, out: string[] = [], depth = 0): string[] {
	if (depth > 8) return out;
	if (typeof input === "string") {
		if (key && PATH_KEY_SET.has(key.toLowerCase())) {
			const trimmed = input.trim();
			if (trimmed) out.push(trimmed);
		}
		return out;
	}
	if (Array.isArray(input)) {
		for (const item of input) collectPathCandidates(item, key, out, depth + 1);
		return out;
	}
	if (input && typeof input === "object") {
		for (const [childKey, value] of Object.entries(input as Record<string, unknown>)) {
			collectPathCandidates(value, childKey, out, depth + 1);
		}
	}
	return out;
}

/** grep / glob / ast_grep 的 path 支持分号分隔的多路径（"src; tests"），必须逐项判定。 */
export function splitPathEntries(value: string): string[] {
	return value
		.split(";")
		.map(entry => entry.trim())
		.filter(Boolean);
}

function protectedHit(text: string): string | undefined {
	return PROTECTED_TOKENS.find(token => text.includes(token));
}

export function decideToolCall(
	toolName: string,
	input: Record<string, unknown> | undefined,
	cwd: string,
	g: GuardEnv,
	reflex: ReflexState = createReflexState(),
): { block: boolean; reason?: string; code?: string } {
	const tool = String(toolName ?? "").toLowerCase();

	if (!g.worker) return { block: true, code: "not-worker", reason: "守卫未进入工人模式" };
	if (INTERACTIVE_TOOLS.includes(tool)) return { block: true, code: "interactive", reason: SELF_DECIDE_INSTRUCTION };
	if (reflex.stalledLoop && (tool === "bash" || MUTATING_TOOLS.includes(tool))) {
		return { block: true, code: "stalled_loop", reason: STALLED_LOOP_INSTRUCTION };
	}
	if (!(ALLOWED_TOOLS as readonly string[]).includes(tool)) {
		return { block: true, code: "default-deny", reason: `${DEFAULT_DENY_INSTRUCTION}（被拦工具：${toolName}）` };
	}

	if (READ_TOOLS.includes(tool)) {
		const candidates = collectPathCandidates(input).flatMap(splitPathEntries);
		if (candidates.length === 0) return { block: false };
		for (const target of candidates) {
			if (URI_RE.test(target)) {
				return {
					block: true,
					code: "uri-target",
					reason:
						`ALMA-OMP 工人守卫：只读工具目标 \`${target}\` 是 URL/内部 URI，已拦` +
						"（read 支持 URL 抓取与 memory://、skill://、agent:// 等内部资源，本 lane 一律不允许）。",
				};
			}
			const { abs, rel, inside } = resolveTarget(target, cwd);
			if (inside) continue;
			if (
				g.extraReadPaths.some(extra => abs === extra || abs.startsWith(extra.endsWith(path.sep) ? extra : extra + path.sep))
			) {
				continue;
			}
			return { block: true, code: "read-escape", reason: `ALMA-OMP 工人守卫：只读工具目标 \`${rel}\` 在 lane 工作区之外，已拦。` };
		}
		return { block: false };
	}

	if (MUTATING_TOOLS.includes(tool)) {
		const candidates = collectPathCandidates(input);
		if (candidates.length === 0) {
			return { block: true, code: "no-path", reason: "ALMA-OMP 工人守卫：写工具缺少可判定路径，已拦（fail closed）。" };
		}
		for (const target of candidates) {
			if (URI_RE.test(target)) {
				return {
					block: true,
					code: "uri-target",
					reason: `ALMA-OMP 工人守卫：写工具目标 \`${target}\` 是 URL/内部 URI，已拦。`,
				};
			}
			if (target.includes(";")) {
				return {
					block: true,
					code: "ambiguous-path",
					reason: `ALMA-OMP 工人守卫：写目标 \`${target}\` 含分号（可能是多目标拼接），无法证明落点，已拦（fail closed）。`,
				};
			}
			const hit = protectedHit(target);
			if (hit) return { block: true, code: "protected", reason: `ALMA-OMP 工人守卫：受保护路径 ${hit}，已拦。` };
			const { rel, inside } = resolveTarget(target, cwd);
			if (!inside) {
				return { block: true, code: "write-escape", reason: `ALMA-OMP 工人守卫：目标 \`${rel}\` 逃逸 lane 工作区，已拦。` };
			}
			if (!g.allowPaths.some(p => matchesAllowPattern(rel, p))) {
				return {
					block: true,
					code: "write-out-of-scope",
					reason:
						`ALMA-OMP 工人守卫：目标 \`${rel}\` 不在授权白名单 ALMA_OMP_LANE_ALLOW_PATHS=[${g.allowPaths.join(", ")}] 内，已拦。` +
						"若确需跨界修改，请以 BLOCKED: + QUESTION: + RECOMMENDED: 上报编排者。",
				};
			}
		}
		return { block: false };
	}

	if (tool === "bash") return decideBash(input, cwd, g);

	return { block: false };
}

export function decideBash(
	input: Record<string, unknown> | undefined,
	cwd: string,
	g: GuardEnv,
): { block: boolean; reason?: string; code?: string } {
	if (!g.allowBash) return { block: true, code: "bash-disabled", reason: BASH_DISABLED_INSTRUCTION };
	const command = String(input?.command ?? "");
	if (!command.trim()) return { block: true, code: "bash-empty", reason: "ALMA-OMP 工人守卫：空命令，已拦。" };

	if (input?.async === true || input?.pty === true) {
		return { block: true, code: "bash-detached", reason: "ALMA-OMP 工人守卫：禁止 async/pty 执行（脱离监督），已拦。" };
	}
	const envInput = input?.env;
	if (envInput && typeof envInput === "object" && Object.keys(envInput as Record<string, unknown>).length > 0) {
		return {
			block: true,
			code: "bash-env-inject",
			reason: "ALMA-OMP 工人守卫：bash 不得注入 env（可改 PATH / 劫持二进制 / 覆盖守卫变量），已拦。",
		};
	}
	const bashCwd = typeof input?.cwd === "string" && input.cwd.trim() ? input.cwd.trim() : cwd;
	const cwdTarget = resolveTarget(bashCwd, cwd);
	if (!cwdTarget.inside) {
		return { block: true, code: "bash-cwd-escape", reason: `ALMA-OMP 工人守卫：bash cwd \`${bashCwd}\` 在 lane 工作区之外，已拦。` };
	}

	for (const secret of [g.receiptPath, g.guardPath, g.runDir].filter((v): v is string => Boolean(v))) {
		if (command.includes(secret)) {
			return { block: true, code: "bash-touches-guard", reason: `ALMA-OMP 工人守卫：命令触及守卫自身资产（${secret}），已拦。` };
		}
	}
	if (command.includes("ALMA_OMP_")) {
		return { block: true, code: "bash-env-override", reason: "ALMA-OMP 工人守卫：命令试图改写守卫环境变量，已拦。" };
	}
	const hit = protectedHit(command);
	if (hit) return { block: true, code: "bash-protected", reason: `ALMA-OMP 工人守卫：命令触及受保护片段 ${hit}，已拦。` };

	// 收集全部命中规则（不短路），便于审计「到底哪些红线被触发」。
	const hits = BASH_DENY_PATTERNS.filter(rule => rule.re.test(command));
	if (hits.length > 0) {
		return {
			block: true,
			code: `bash-deny:${hits.map(rule => rule.id).join("+")}`,
			reason: `ALMA-OMP 工人守卫：${hits.map(rule => `${rule.why}（规则 ${rule.id}）`).join("；")}，已拦。`,
		};
	}
	return { block: false };
}

export function normalizeToolSig(toolName: string, input?: Record<string, unknown>): string {
	const t = String(toolName || "").toLowerCase();
	if (t === "bash") return `bash:${String(input?.command ?? "").trim().replace(/\s+/g, " ").slice(0, 200)}`;
	if (MUTATING_TOOLS.includes(t) || READ_TOOLS.includes(t)) return `${t}:${inputPath(input)}`;
	return `${t}:${JSON.stringify(input ?? {}).slice(0, 160)}`;
}

export function recordToolResult(
	state: ReflexState,
	event: { toolName: string; input?: Record<string, unknown>; isError: boolean },
): { action: "none" | "inject_reflex" | "stalled_loop"; message?: string } {
	if (!event.isError) {
		state.consecutiveErrors = 0;
		state.sameSigErrors = 0;
		state.lastFailSig = "";
		return { action: "none" };
	}
	state.consecutiveErrors += 1;
	const sig = normalizeToolSig(event.toolName, event.input);
	if (sig === state.lastFailSig) state.sameSigErrors += 1;
	else {
		state.lastFailSig = sig;
		state.sameSigErrors = 1;
	}
	if (state.consecutiveErrors >= REFLEX_STALL_THRESHOLD) {
		state.stalledLoop = true;
		return { action: "stalled_loop", message: STALLED_LOOP_INSTRUCTION };
	}
	if (state.consecutiveErrors >= REFLEX_WARN_THRESHOLD || state.sameSigErrors >= REFLEX_WARN_THRESHOLD) {
		return { action: "inject_reflex", message: REFLEX_PROMPT_INJECTION };
	}
	return { action: "none" };
}

export function appendLaneEvent(eventsPath: string | undefined, record: Record<string, unknown>): void {
	if (!eventsPath) return;
	try {
		mkdirSync(path.dirname(eventsPath), { recursive: true });
		appendFileSync(eventsPath, `${JSON.stringify({ ts: new Date().toISOString(), ...record })}\n`, "utf8");
	} catch {
		// 旁路遥测写盘失败不阻断工人主流程
	}
}

export function guardFileHash(): { path: string; sha256: string } {
	const guardPath = fileURLToPath(import.meta.url);
	return { path: guardPath, sha256: createHash("sha256").update(readFileSync(guardPath)).digest("hex") };
}

/** 激活即写 receipt；写不成就抛错（omp 侧受信扩展加载失败即致命）。 */
export function writeReceipt(g: GuardEnv, cwd: string): Record<string, unknown> {
	const { path: selfPath, sha256 } = guardFileHash();
	const receipt = {
		schema: GUARD_SCHEMA,
		guard_version: GUARD_VERSION,
		guard_path: selfPath,
		guard_sha256: sha256,
		pid: process.pid,
		lane_id: g.laneId,
		run_id: g.runId,
		attempt: g.attempt,
		cwd,
		allow_paths: g.allowPaths,
		allow_bash: g.allowBash,
		allowed_tools: [...ALLOWED_TOOLS],
		extra_read_paths: g.extraReadPaths,
		created_at: new Date().toISOString(),
	};
	mkdirSync(path.dirname(g.receiptPath), { recursive: true });
	const tmp = `${g.receiptPath}.tmp-${process.pid}`;
	writeFileSync(tmp, `${JSON.stringify(receipt, null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
	renameSync(tmp, g.receiptPath);
	return receipt;
}

/**
 * session_start 触发时回写 receipt：把「模块被加载」升级为「运行时确实调用了本守卫的 handler」。
 * 这仍不是「tool_call 拦截生效」的证明（那要看 lane.events.jsonl 里第一条 tool_call 记录）。
 * 回写失败不抛错：基础 receipt 仍在，编排者按缺失字段决定是否 fail closed。
 */
export function markSessionStart(receiptPath: string): boolean {
	try {
		const receipt = JSON.parse(readFileSync(receiptPath, "utf8")) as Record<string, unknown>;
		receipt.session_start_seen = true;
		receipt.session_start_at = new Date().toISOString();
		const tmp = `${receiptPath}.tmp-${process.pid}`;
		writeFileSync(tmp, `${JSON.stringify(receipt, null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
		renameSync(tmp, receiptPath);
		return true;
	} catch {
		return false;
	}
}

export default function almaOmpGuard(pi: {
	on: (event: string, handler: (event: any, ctx: any) => any) => void;
}) {
	const g = readGuardEnv(process.env);
	const receipt = writeReceipt(g, process.cwd());
	const reflex = createReflexState();

	pi.on("tool_call", (event, ctx) => {
		const verdict = decideToolCall(
			event?.toolName,
			event?.input as Record<string, unknown> | undefined,
			ctx?.cwd ?? process.cwd(),
			g,
			reflex,
		);
		appendLaneEvent(g.eventsPath, {
			type: "tool_call",
			tool: event?.toolName,
			blocked: verdict.block,
			code: verdict.code ?? null,
		});
		if (!verdict.block) return undefined;
		return { block: true, reason: verdict.reason ?? "ALMA-OMP 工人守卫：已拦。" };
	});

	pi.on("tool_result", (event) => {
		const res = recordToolResult(reflex, {
			toolName: event?.toolName,
			input: event?.input as Record<string, unknown> | undefined,
			isError: Boolean(event?.isError),
		});
		appendLaneEvent(g.eventsPath, {
			type: "tool_result",
			tool: event?.toolName,
			is_error: Boolean(event?.isError),
			consecutive_errors: reflex.consecutiveErrors,
			reflex_action: res.action,
		});
		if (res.action === "none" || !res.message) return undefined;
		const baseContent = Array.isArray(event?.content) ? event.content : [];
		return { content: [...baseContent, { type: "text", text: `\n\n${res.message}` }] };
	});

	pi.on("session_start", (_event, ctx) => {
		const marked = markSessionStart(g.receiptPath);
		appendLaneEvent(g.eventsPath, { type: "session_start", receipt_updated: marked });
		ctx?.ui?.notify?.(
			`ALMA-OMP 工人守卫已生效（receipt pid=${receipt.pid}，bash=${g.allowBash ? "on" : "off"}）`,
			"warning",
		);
	});
}

// 自检：ALMA_OMP_GUARD_SELFTEST=1 bun alma-omp-guard.ts（纯函数离线断言，不加载 omp）
if (process.env.ALMA_OMP_GUARD_SELFTEST === "1") {
	const check = (ok: boolean, name: string) => {
		if (!ok) {
			console.error(`FAIL: ${name}`);
			process.exit(1);
		}
		console.log(`ok: ${name}`);
	};
	const baseEnv = (over: Record<string, string> = {}): GuardEnv => ({
		worker: true,
		receiptPath: "/run/guard-receipt.json",
		allowPaths: ["src/", "docs/*.md"],
		allowBash: false,
		laneId: "lane-a",
		runId: "run-1",
		attempt: 1,
		extraReadPaths: ["/run"],
		...over,
	});
	const cwd = "/work/lane";
	const g = baseEnv();

	check(INTERACTIVE_TOOLS.includes("ask"), "ask 属交互工具");
	check(decideToolCall("ask", {}, cwd, g).code === "interactive", "ask 被拦并回灌自决指令");
	check(decideToolCall("Ask_Question", {}, cwd, g).code === "interactive", "大小写不敏感");
	check(decideToolCall("task", {}, cwd, g).code === "default-deny", "task 默认拒绝");
	check(decideToolCall("browser", {}, cwd, g).code === "default-deny", "browser 默认拒绝");
	check(decideToolCall("mcp__x__y", {}, cwd, g).code === "default-deny", "MCP 工具默认拒绝");
	check(decideToolCall("github", {}, cwd, g).code === "default-deny", "github 工具默认拒绝");
	check(!decideToolCall("read", { path: "src/a.ts" }, cwd, g).block, "工作区内读放行");
	check(decideToolCall("read", { path: "/etc/passwd" }, cwd, g).code === "read-escape", "工作区外读被拦");
	check(!decideToolCall("read", { path: "/run/brief.txt" }, cwd, g).block, "额外只读路径放行");
	check(!decideToolCall("grep", {}, cwd, g).block, "无路径 grep 视为 cwd 放行");
	check(!decideToolCall("write", { path: "src/a.ts" }, cwd, g).block, "白名单内写放行");
	check(!decideToolCall("edit", { path: "docs/x.md" }, cwd, g).block, "白名单 glob 放行");
	check(decideToolCall("write", { path: "README.md" }, cwd, g).code === "write-out-of-scope", "越界写被拦");
	check(decideToolCall("write", { path: "../outside.txt" }, cwd, g).code === "write-escape", "逃逸写被拦");
	check(decideToolCall("write", { path: ".env" }, cwd, g).code === "protected", "受保护路径被拦");
	check(decideToolCall("edit", { content: "x" }, cwd, g).code === "no-path", "写工具缺路径 fail closed");
	check(decideToolCall("bash", { command: "ls" }, cwd, g).code === "bash-disabled", "默认禁用 bash");
	check(!decideToolCall("todo", {}, cwd, g).block, "todo 放行");

	const gb = baseEnv({ allowBash: true });
	check(!decideToolCall("bash", { command: "git status --short" }, cwd, gb).block, "开启后 git status 放行");
	check(!decideToolCall("bash", { command: "python3 -m unittest -q" }, cwd, gb).block, "开启后测试命令放行");
	for (const [cmd, id] of [
		["git push origin main", "vcs-publish"],
		["git reset --hard HEAD~1", "vcs-destroy"],
		["gh pr create --fill", "forge-cli"],
		["alma herdr send t1 hi", "alma-cli"],
		["hc kill t7", "control-plane"],
		["omp -p 'do it'", "nested-agent"],
		["curl https://example.com", "network"],
		["sudo rm -rf /", "privilege"],
		["launchctl load x.plist", "system-config"],
		["pkill -f omp", "process-kill"],
		["rm -rf build", "rm-force"],
		["dd if=/dev/zero of=/dev/disk0", "disk"],
		["npm publish", "package-publish"],
		["echo x > /tmp/out", "redirect-escape"],
	] as const) {
		const v = decideToolCall("bash", { command: cmd }, cwd, gb);
		check(v.block && (v.code ?? "").split(":")[1]?.split("+").includes(id), `bash 拒绝表命中 ${id}（${cmd}）`);
	}
	check(
		decideToolCall("bash", { command: "cat /run/guard-receipt.json" }, cwd, gb).code === "bash-touches-guard",
		"触及 receipt 被拦",
	);
	check(
		decideToolCall("bash", { command: "ALMA_OMP_WORKER=0 omp -p x" }, cwd, gb).code === "bash-env-override",
		"改写守卫 env 被拦",
	);
	check(decideToolCall("bash", { command: "ls", cwd: "/tmp" }, cwd, gb).code === "bash-cwd-escape", "bash cwd 逃逸被拦");
	check(decideToolCall("bash", { command: "ls", async: true }, cwd, gb).code === "bash-detached", "async bash 被拦");
	check(decideToolCall("bash", { command: "cat ~/.ssh/id_rsa" }, cwd, gb).code === "bash-protected", "bash 触及密钥被拦");
	check(!decideToolCall("bash", { command: "git commit -m x" }, cwd, gb).block, "本地 commit 放行（landing 仍由编排者做）");

	const stalled = createReflexState();
	stalled.stalledLoop = true;
	check(decideToolCall("bash", { command: "ls" }, cwd, gb, stalled).code === "stalled_loop", "断路器拦 bash");
	check(decideToolCall("write", { path: "src/a.ts" }, cwd, g, stalled).code === "stalled_loop", "断路器拦写");

	const r = createReflexState();
	check(recordToolResult(r, { toolName: "bash", input: { command: "x" }, isError: true }).action === "none", "1 次报错不注入");
	check(recordToolResult(r, { toolName: "bash", input: { command: "x" }, isError: true }).action === "none", "2 次报错不注入");
	check(
		recordToolResult(r, { toolName: "bash", input: { command: "x" }, isError: true }).action === "inject_reflex",
		"3 次报错注入反射提示",
	);
	check(recordToolResult(r, { toolName: "bash", input: { command: "x" }, isError: false }).action === "none", "成功清零");
	for (let i = 1; i <= 6; i++) recordToolResult(r, { toolName: "bash", input: { command: `f${i}` }, isError: true });
	check(r.stalledLoop, "6 次报错触发 stalled_loop");

	let threw = false;
	try {
		readGuardEnv({ ALMA_OMP_WORKER: "0" } as NodeJS.ProcessEnv);
	} catch {
		threw = true;
	}
	check(threw, "非工人模式抛错（不静默放行）");
	for (const missing of ["ALMA_OMP_GUARD_RECEIPT", "ALMA_OMP_LANE_ALLOW_PATHS", "ALMA_OMP_LANE_ID", "ALMA_OMP_RUN_ID", "ALMA_OMP_ATTEMPT"]) {
		let t = false;
		const env: Record<string, string> = {
			ALMA_OMP_WORKER: "1",
			ALMA_OMP_GUARD_RECEIPT: "/run/r.json",
			ALMA_OMP_LANE_ALLOW_PATHS: "src/",
			ALMA_OMP_LANE_ID: "l",
			ALMA_OMP_RUN_ID: "r",
			ALMA_OMP_ATTEMPT: "1",
		};
		delete env[missing];
		try {
			readGuardEnv(env as NodeJS.ProcessEnv);
		} catch {
			t = true;
		}
		check(t, `缺 ${missing} 时 fail closed`);
	}
	check(parseAllowPaths("a/, ./b/c.ts ,, ").join("|") === "a/|b/c.ts", "白名单解析");
	check(matchesAllowPattern("src/x/y.ts", "src/"), "目录前缀匹配");
	check(!matchesAllowPattern("srcx/y.ts", "src/"), "目录前缀不越界");
	check(guardFileHash().sha256.length === 64, "自哈希可计算");

	// ---- 多路径 / URI / bash env（本轮按 17.4.2 工具输入形状加固） ----
	check(
		decideToolCall("grep", { path: "src; /etc/passwd" }, cwd, g).code === "read-escape",
		"分号多路径逐项判定（src; /etc/passwd 被拦）",
	);
	check(!decideToolCall("grep", { path: "src; docs" }, cwd, g).block, "分号多路径都在工作区内则放行");
	check(decideToolCall("read", { path: "https://example.com/x" }, cwd, g).code === "uri-target", "read URL 被拦（否则可联网抓取）");
	check(decideToolCall("read", { path: "memory://notes" }, cwd, g).code === "uri-target", "read 内部 URI 被拦");
	check(decideToolCall("glob", { path: "src/**; /etc/**" }, cwd, g).code === "read-escape", "glob 分号多路径逃逸被拦");
	check(
		decideToolCall("write", { path: "src/a.ts", extra: { path: "../outside.txt" } }, cwd, g).code === "write-escape",
		"嵌套路径键逃逸被拦",
	);
	check(
		decideToolCall("edit", { path: "src/a.ts", edits: [{ op: "update", rename: "../evil.ts", diff: "" }] }, cwd, g).code ===
			"write-escape",
		"edit rename 逃逸被拦",
	);
	check(
		!decideToolCall("edit", { path: "src/a.ts", edits: [{ op: "update", rename: "src/b.ts", diff: "" }] }, cwd, g).block,
		"edit rename 在白名单内放行",
	);
	check(
		decideToolCall("write", { path: "src/a.ts", paths: ["src/b.ts", "/etc/x"] }, cwd, g).code === "write-escape",
		"paths 数组中任一逃逸即拦",
	);
	check(decideToolCall("write", { path: "src/a;b.ts" }, cwd, g).code === "ambiguous-path", "写目标含分号 fail closed");
	check(decideToolCall("bash", { command: "ls", env: { PATH: "/tmp" } }, cwd, gb).code === "bash-env-inject", "bash env 注入被拦");
	check(!decideToolCall("bash", { command: "ls", env: {} }, cwd, gb).block, "空 env 不拦");
	check(collectPathCandidates({ path: "a", edits: [{ rename: "b" }], other: "c" }).join("|") === "a|b", "路径候选收集（任意层级）");
	check(splitPathEntries("src; docs ;").join("|") === "src|docs", "分号拆分");

	// ---- 已知局限：断言「不会被拦」，避免把启发式拒绝表当成沙箱 ----
	check(
		!decideToolCall("bash", { command: "python3 tools/run.py" }, cwd, gb).block,
		"已知局限：解释器执行脚本不被拦（bash 一开即可绕过全部规则）",
	);
	check(!decideToolCall("bash", { command: "ln -s /etc/passwd src/link" }, cwd, gb).block, "已知局限：建符号链接不被拦");
	check(!decideToolCall("read", { path: "src/link" }, cwd, g).block, "已知局限：路径按词法解析，不解 symlink");

	// ---- receipt 回写（session_start 证据） ----
	const tmpDir = mkdtempSync(path.join(tmpdir(), "alma-omp-guard-"));
	try {
		const receiptFile = path.join(tmpDir, "receipt.json");
		writeFileSync(receiptFile, JSON.stringify({ schema: GUARD_SCHEMA }), "utf8");
		check(markSessionStart(receiptFile) === true, "session_start 回写 receipt 成功");
		check(JSON.parse(readFileSync(receiptFile, "utf8")).session_start_seen === true, "receipt 带 session_start_seen");
		check(markSessionStart(path.join(tmpDir, "missing.json")) === false, "receipt 缺失时回写失败但不抛错");
	} finally {
		rmSync(tmpDir, { recursive: true, force: true });
	}

	console.log("alma-omp-guard selftest OK");
}
