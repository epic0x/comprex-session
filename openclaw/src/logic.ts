// Pure logic for the comprex session OpenClaw plugin: config, skip rules, the
// threshold decision and the deterministic handoff note. No OpenClaw imports, so
// it runs under plain `node --test`.

export type ComprexConfig = {
  enabled: boolean;
  /** Hand off when the last prompt of a turn used at least this many tokens. */
  thresholdTokens: number;
  /** Channel ids (as reported by OpenClaw, for example "discord", "telegram"). Empty = all channels. */
  channels: string[];
  /** On Discord, only hand off thread sessions (keys that contain ":thread:"). */
  discordThreadsOnly: boolean;
  /** Stop after this many handoffs in a row without a turn below the threshold. 0 = no cap. */
  maxConsecutiveHandoffs: number;
  /** Wait this long after a turn ends before resetting, so a quick follow-up is not cut. */
  idleMs: number;
  /** Regexes for work item ids to list in the note (for example "\\b[A-Z][A-Z0-9]+-\\d+\\b"). */
  workItemPatterns: string[];
  /** Rows of the old transcript to scan for the note. */
  scanMessages: number;
  /** Optional Gateway WebSocket URL for the RPC fallback. Defaults to the local Gateway. */
  gatewayUrl?: string;
};

export const DEFAULT_CONFIG: ComprexConfig = {
  enabled: true,
  thresholdTokens: 120_000,
  channels: [],
  discordThreadsOnly: true,
  maxConsecutiveHandoffs: 3,
  idleMs: 5_000,
  workItemPatterns: [],
  scanMessages: 60,
};

function num(v: unknown, fallback: number, min = 0): number {
  const n = typeof v === "number" ? v : typeof v === "string" ? Number(v) : NaN;
  return Number.isFinite(n) && n >= min ? Math.floor(n) : fallback;
}

function strList(v: unknown): string[] | undefined {
  if (typeof v === "string") {
    return v
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }
  if (Array.isArray(v)) {
    return v.filter((s): s is string => typeof s === "string" && s.trim() !== "").map((s) => s.trim());
  }
  return undefined;
}

export function resolveConfig(raw: Record<string, unknown> | undefined): ComprexConfig {
  const r = raw ?? {};
  return {
    enabled: typeof r.enabled === "boolean" ? r.enabled : DEFAULT_CONFIG.enabled,
    thresholdTokens: num(r.thresholdTokens, DEFAULT_CONFIG.thresholdTokens, 1),
    channels: (strList(r.channels) ?? DEFAULT_CONFIG.channels).map((c) => c.toLowerCase()),
    discordThreadsOnly:
      typeof r.discordThreadsOnly === "boolean" ? r.discordThreadsOnly : DEFAULT_CONFIG.discordThreadsOnly,
    maxConsecutiveHandoffs: num(r.maxConsecutiveHandoffs, DEFAULT_CONFIG.maxConsecutiveHandoffs),
    idleMs: num(r.idleMs, DEFAULT_CONFIG.idleMs),
    workItemPatterns: strList(r.workItemPatterns) ?? DEFAULT_CONFIG.workItemPatterns,
    scanMessages: num(r.scanMessages, DEFAULT_CONFIG.scanMessages, 1),
    ...(typeof r.gatewayUrl === "string" && r.gatewayUrl.trim() ? { gatewayUrl: r.gatewayUrl.trim() } : {}),
  };
}

/** Prompt size of one model call: fresh input plus cached input. Output is not part of the prompt. */
export function promptTokensFromUsage(
  usage: { input?: number; cacheRead?: number; cacheWrite?: number } | undefined,
): number {
  if (!usage) {
    return 0;
  }
  const n = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : 0);
  return n(usage.input) + n(usage.cacheRead) + n(usage.cacheWrite);
}

export type SessionFacts = {
  sessionKey?: string;
  /** ctx.channelId or ctx.messageProvider from the hook context. */
  channel?: string;
  /** ctx.trigger from the hook context ("user", "cron", "heartbeat", "memory", ...). */
  trigger?: string;
  /** The user's text for the turn, used to skip slash commands. */
  prompt?: string;
};

/** Why a session is never handed off, or undefined when it is eligible. */
export function skipReason(facts: SessionFacts, cfg: ComprexConfig): string | undefined {
  const key = facts.sessionKey?.trim();
  if (!key) {
    return "no_session_key";
  }
  const lower = key.toLowerCase();
  // Sub-agent, cron and other internal sessions keep their own lifecycle.
  if (/(^|:)(subagent|cron|acp|hook|heartbeat|dashboard):/.test(lower)) {
    return "internal_session";
  }
  if (facts.trigger && facts.trigger !== "user") {
    return "not_user_turn";
  }
  if (facts.prompt && facts.prompt.trimStart().startsWith("/")) {
    return "slash_command";
  }
  const channel = (facts.channel ?? "").toLowerCase();
  if (cfg.channels.length > 0 && !cfg.channels.includes(channel)) {
    return "channel_not_enabled";
  }
  if (channel === "discord" && cfg.discordThreadsOnly && !lower.includes(":thread:")) {
    return "discord_not_thread";
  }
  return undefined;
}

export type HandoffDecisionInput = {
  lastPromptTokens: number | undefined;
  running: boolean;
  pendingSubagents: number;
  consecutive: number;
  forced?: boolean;
};

/** [decision, reason]. Never while a turn runs or a sub-agent of this session is still out. */
export function shouldHandoff(input: HandoffDecisionInput, cfg: ComprexConfig): [boolean, string] {
  if (!cfg.enabled) {
    return [false, "disabled"];
  }
  if (input.running) {
    return [false, "turn_running"];
  }
  if (input.pendingSubagents > 0) {
    return [false, "live_subagent"];
  }
  if (input.forced) {
    return [true, "forced"];
  }
  const tokens = Math.max(0, Math.floor(input.lastPromptTokens ?? 0));
  if (tokens < cfg.thresholdTokens) {
    return [false, "below_threshold"];
  }
  if (cfg.maxConsecutiveHandoffs > 0 && input.consecutive >= cfg.maxConsecutiveHandoffs) {
    return [false, "max_consecutive_handoffs"];
  }
  return [true, `threshold:${tokens}`];
}

export type NoteMessage = { role: string; text: string; id?: string | number };
export type PendingSubagent = { key: string; label?: string; runId?: string; startedAt?: number };

const PR_URL = /https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/(?:pull|issues)\/\d+/g;
const SHORT_REF = /(?<![\w/])[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+#\d+\b/g;
const REPLY_PREFIX = /^\[Replying to: [\s\S]*?\]\s*\n+/;

function uniq(items: Iterable<string>, limit: number): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const it of items) {
    if (!seen.has(it)) {
      seen.add(it);
      out.push(it);
    }
    if (out.length >= limit) {
      break;
    }
  }
  return out;
}

function excerpt(text: string, limit: number, tail = false): string {
  const t = text.replace(/\s+\n/g, "\n").trim();
  if (t.length <= limit) {
    return t;
  }
  return tail ? `…${t.slice(-limit)}` : `${t.slice(0, limit)}…`;
}

export function compilePatterns(patterns: readonly string[] | undefined): RegExp[] {
  const out: RegExp[] = [];
  for (const p of patterns ?? []) {
    try {
      out.push(new RegExp(p, "g"));
    } catch {
      // Invalid user regex: skip it.
    }
  }
  return out;
}

/** Text of one transcript message in the shapes OpenClaw hooks pass (string or content parts). */
export function messageText(message: unknown): { role: string; text: string } | undefined {
  if (!message || typeof message !== "object") {
    return undefined;
  }
  const m = message as { role?: unknown; content?: unknown };
  const role = typeof m.role === "string" ? m.role : "";
  let text = "";
  if (typeof m.content === "string") {
    text = m.content;
  } else if (Array.isArray(m.content)) {
    text = m.content
      .map((p) =>
        p && typeof p === "object" && (p as { type?: unknown }).type === "text"
          ? String((p as { text?: unknown }).text ?? "")
          : "",
      )
      .filter(Boolean)
      .join("\n");
  }
  return { role, text: text.trim() };
}

export type BuildNoteInput = {
  oldSessionId: string;
  sessionKey: string;
  title?: string;
  /** Newest first. */
  messages: NoteMessage[];
  lastPromptTokens?: number;
  subagents?: PendingSubagent[];
  workItemPatterns?: readonly string[];
};

/** Short deterministic continuity note for the first turn of the new session. No model call. */
export function buildNote(input: BuildNoteInput): string {
  const rows = input.messages;
  const lastUser = rows.find((r) => r.role === "user" && r.text.trim());
  const lastAsst = rows.find((r) => r.role === "assistant" && r.text.trim());
  const blob = rows.map((r) => r.text).join("\n");
  const links = uniq(blob.match(PR_URL) ?? [], 12);
  const items = uniq(
    compilePatterns(input.workItemPatterns).flatMap((re) => blob.match(re) ?? []),
    10,
  );
  const short = uniq(
    (blob.match(SHORT_REF) ?? []).filter((s) => !items.includes(s)),
    10,
  );
  const tokens = input.lastPromptTokens ? Math.floor(input.lastPromptTokens) : 0;
  const lines: string[] = [
    `[System note: Session handoff (comprex session). You are the Handoff agent for this chat, ` +
      `not a sub-agent: the main session for this chat, opened fresh; it continues session ` +
      `${input.oldSessionId} (thread "${input.title || "untitled"}"), which was retired instead of compacted` +
      (tokens ? ` at ~${tokens.toLocaleString("en-US")} prompt tokens` : "") +
      ".",
    `The full, exact history is still in that session. When the user refers to earlier work, ` +
      `or you need a detail (ids, commands, decisions, numbers), call sessions_search with ` +
      `sessionKey="${input.sessionKey}" and keywords, keep hits whose sessionId is "${input.oldSessionId}", ` +
      `then call sessions_history with that sessionKey, sessionId and the hit's messageId. ` +
      `Do not guess or reconstruct from memory.`,
  ];
  if (lastUser) {
    const ask = lastUser.text.replace(REPLY_PREFIX, "");
    lines.push(
      `Last user message in the old session${lastUser.id !== undefined ? ` (msg ${lastUser.id})` : ""}: ` +
        excerpt(ask, 500, true),
    );
  }
  if (lastAsst) {
    lines.push(
      `Last assistant reply in the old session${lastAsst.id !== undefined ? ` (msg ${lastAsst.id})` : ""}: ` +
        excerpt(lastAsst.text, 600),
    );
  }
  const subs = input.subagents ?? [];
  if (subs.length > 0) {
    lines.push(
      "Sub-agents this chat started that have not reported back yet. They are still doing their " +
        "jobs: do NOT start the same work yourself; wait for their result, read their session with " +
        "sessions_history, or stop them first:",
    );
    for (const s of subs.slice(0, 8)) {
      lines.push(`- ${s.key}${s.runId ? ` (run ${s.runId})` : ""}: ${excerpt(s.label || "(goal not recorded)", 220)}`);
    }
  }
  if (items.length > 0) {
    lines.push(`Work item ids seen recently: ${items.join(", ")}`);
  }
  if (links.length > 0) {
    lines.push(`PR/issue links seen recently: ${links.join(", ")}`);
  }
  if (short.length > 0) {
    lines.push(`Other refs seen recently: ${short.join(", ")}`);
  }
  lines.push("Do not announce this note unless asked; just continue the work.]");
  return lines.join("\n");
}
