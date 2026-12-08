// Comprex session for OpenClaw: when a chat's last prompt passes a token
// threshold, the chat moves to a fresh session between turns and the first
// turn of that session gets a short deterministic note pointing at the old one.
//
// OpenClaw APIs used (all exist in openclaw/openclaw, see README "OpenClaw API map"):
//   api.on("llm_output" | "before_agent_run" | "agent_end" | "subagent_spawned" |
//          "subagent_ended" | "before_prompt_build" | "session_start", ...)
//   api.runtime.agent.session.getSessionEntryAsync({ sessionKey, agentId })
//   api.runtime.gateway.isAvailable() / request("sessions.reset", { key, reason, expectedSessionId })
//   api.runtime.state.resolveStateDir()
//   openclaw/plugin-sdk/gateway-runtime callGatewayFromCli (fallback when the in-process
//   request is refused because the plugin is not bundled or trusted official)
import fs from "node:fs";
import path from "node:path";
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import {
  type ComprexConfig,
  type NoteMessage,
  type PendingSubagent,
  buildNote,
  messageText,
  promptTokensFromUsage,
  resolveConfig,
  shouldHandoff,
  skipReason,
} from "./logic.ts";

const PLUGIN_ID = "comprex-session";

type Logger = { info: (m: string) => void; warn: (m: string) => void };

type KeyState = {
  sessionId?: string;
  agentId?: string;
  channel?: string;
  lastPromptTokens: number;
  running: boolean;
  /** Newest first, bounded by scanMessages. */
  messages: NoteMessage[];
  timer?: ReturnType<typeof setTimeout>;
};

type Ledger = {
  /** Notes waiting for the first turn of the new session, keyed by session key. */
  pending: Record<string, { oldSessionId: string; note: string; createdAt: number }>;
  /** Handoffs in a row per session key since the last turn below the threshold. */
  chains: Record<string, number>;
  /** Audit trail, bounded. */
  handoffs: Array<{ at: number; sessionKey: string; oldSessionId: string; reason: string; via: string }>;
};

function readLedger(file: string): Ledger {
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as Partial<Ledger>;
    return { pending: raw.pending ?? {}, chains: raw.chains ?? {}, handoffs: raw.handoffs ?? [] };
  } catch {
    return { pending: {}, chains: {}, handoffs: [] };
  }
}

function writeLedger(file: string, data: Ledger): void {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(data, null, 1));
  fs.renameSync(tmp, file);
}

export default definePluginEntry({
  id: PLUGIN_ID,
  name: "Comprex session",
  description:
    "Hand off long chats to a fresh session instead of compacting them. The fresh session gets a deterministic note that points at the old one.",
  register(api) {
    const cfg: ComprexConfig = resolveConfig(api.pluginConfig);
    const log: Logger = api.logger;
    const keys = new Map<string, KeyState>();
    /** Sub-agents per requester session key that have not ended yet. */
    const subagents = new Map<string, Map<string, PendingSubagent>>();
    const ledgerFile = path.join(api.runtime.state.resolveStateDir(), "plugins", PLUGIN_ID, "ledger.json");

    const state = (key: string): KeyState => {
      let s = keys.get(key);
      if (!s) {
        s = { lastPromptTokens: 0, running: false, messages: [] };
        keys.set(key, s);
      }
      return s;
    };

    const updateLedger = (fn: (l: Ledger) => void) => {
      const l = readLedger(ledgerFile);
      fn(l);
      l.handoffs = l.handoffs.slice(-2000);
      writeLedger(ledgerFile, l);
    };

    // Ask the Gateway to rotate the session. The guarded reset only acts when the
    // session id is still the one we read, so a /new or a newer turn wins.
    const requestReset = async (key: string, s: KeyState): Promise<string | undefined> => {
      const params: Record<string, unknown> = {
        key,
        reason: "new",
        ...(s.agentId ? { agentId: s.agentId } : {}),
        ...(s.sessionId ? { expectedSessionId: s.sessionId } : {}),
      };
      try {
        if (await api.runtime.gateway.isAvailable()) {
          await api.runtime.gateway.request("sessions.reset", params, {
            scopes: ["operator.admin"],
            timeoutMs: 30_000,
          });
          return "gateway.request";
        }
      } catch (err) {
        log.info(`comprex-session: in-process sessions.reset refused (${String(err)}); trying the Gateway RPC client`);
      }
      try {
        const { callGatewayFromCli } = await import("openclaw/plugin-sdk/gateway-runtime");
        await callGatewayFromCli(
          "sessions.reset",
          { ...(cfg.gatewayUrl ? { url: cfg.gatewayUrl } : {}), json: true, timeout: "30000" },
          params,
          { progress: false, scopes: ["operator.admin"] },
        );
        return "gateway-rpc";
      } catch (err) {
        log.warn(`comprex-session: sessions.reset failed for ${key}: ${String(err)}`);
        return undefined;
      }
    };

    const maybeHandoff = async (key: string) => {
      const s = keys.get(key);
      if (!s) {
        return;
      }
      s.timer = undefined;
      const pending = subagents.get(key)?.size ?? 0;
      const chain = readLedger(ledgerFile).chains[key] ?? 0;
      const [ok, reason] = shouldHandoff(
        { lastPromptTokens: s.lastPromptTokens, running: s.running, pendingSubagents: pending, consecutive: chain },
        cfg,
      );
      if (!ok) {
        if (reason === "below_threshold" && s.lastPromptTokens > 0 && chain > 0) {
          updateLedger((l) => {
            delete l.chains[key];
          });
        }
        if (reason !== "below_threshold") {
          log.info(`comprex-session: not handing off ${key} (${reason})`);
        }
        return;
      }
      // Confirm against the stored entry: the session id we saw must still be current.
      try {
        const entry = await api.runtime.agent.session.getSessionEntryAsync({
          sessionKey: key,
          ...(s.agentId ? { agentId: s.agentId } : {}),
        });
        if (entry?.sessionId) {
          if (s.sessionId && entry.sessionId !== s.sessionId) {
            return; // the chat already moved on (/new, reset policy)
          }
          s.sessionId = entry.sessionId;
        }
      } catch {
        // Fall through: the guarded reset still protects us when sessionId is known.
      }
      if (!s.sessionId) {
        log.info(`comprex-session: no session id known for ${key}; skipping`);
        return;
      }
      const oldSessionId = s.sessionId;
      const note = buildNote({
        oldSessionId,
        sessionKey: key,
        title: key,
        messages: s.messages,
        lastPromptTokens: s.lastPromptTokens,
        subagents: [...(subagents.get(key)?.values() ?? [])],
        workItemPatterns: cfg.workItemPatterns,
      });
      // Stage the note before the reset so a restart in between still delivers it.
      updateLedger((l) => {
        l.pending[key] = { oldSessionId, note, createdAt: Date.now() };
      });
      if (s.running) {
        return; // a new turn started while we read; the note waits for the next idle window
      }
      const via = await requestReset(key, s);
      if (!via) {
        updateLedger((l) => {
          delete l.pending[key];
        });
        return;
      }
      updateLedger((l) => {
        l.chains[key] = (l.chains[key] ?? 0) + 1;
        l.handoffs.push({ at: Date.now(), sessionKey: key, oldSessionId, reason, via });
      });
      log.info(`comprex-session: ${key} retired ${oldSessionId} (${reason}) via ${via}`);
      s.lastPromptTokens = 0;
      s.messages = [];
    };

    const schedule = (key: string) => {
      const s = state(key);
      if (s.timer) {
        clearTimeout(s.timer);
      }
      s.timer = setTimeout(() => {
        void maybeHandoff(key).catch((err) => log.warn(`comprex-session: handoff check failed: ${String(err)}`));
      }, cfg.idleMs);
      s.timer.unref?.();
    };

    // A turn starts: cancel any pending handoff check and remember routing facts.
    api.on("before_agent_run", (event, ctx) => {
      const key = ctx.sessionKey;
      if (!key) {
        return;
      }
      const s = state(key);
      if (s.timer) {
        clearTimeout(s.timer);
        s.timer = undefined;
      }
      s.running = true;
      s.sessionId = ctx.sessionId ?? s.sessionId;
      s.agentId = ctx.agentId ?? s.agentId;
      s.channel = ctx.channelId ?? ctx.messageProvider ?? s.channel;
      const skip = skipReason(
        { sessionKey: key, channel: s.channel, trigger: ctx.trigger, prompt: event.prompt },
        cfg,
      );
      if (skip) {
        keys.delete(key);
      }
      return undefined;
    });

    // Every model call reports its usage. The last call of a turn is the prompt size that matters.
    api.on("llm_output", (event, ctx) => {
      const key = ctx.sessionKey;
      if (!key || !keys.has(key)) {
        return;
      }
      const s = state(key);
      const tokens = promptTokensFromUsage(event.usage);
      if (tokens > 0) {
        s.lastPromptTokens = tokens;
      }
      s.sessionId = event.sessionId || s.sessionId;
    });

    // The turn ended: keep a bounded tail of the transcript for the note, then check after idleMs.
    api.on("agent_end", (event, ctx) => {
      const key = ctx.sessionKey;
      if (!key || !keys.has(key)) {
        return;
      }
      const s = state(key);
      s.running = false;
      const tail = event.messages.slice(-cfg.scanMessages);
      const rows: NoteMessage[] = [];
      tail.forEach((m, i) => {
        const t = messageText(m);
        if (t && (t.role === "user" || t.role === "assistant") && t.text) {
          rows.push({ role: t.role, text: t.text, id: event.messages.length - tail.length + i });
        }
      });
      s.messages = rows.reverse();
      schedule(key);
    });

    api.on("subagent_spawned", (event, ctx) => {
      const requester = ctx.requesterSessionKey;
      if (!requester) {
        return;
      }
      let m = subagents.get(requester);
      if (!m) {
        m = new Map();
        subagents.set(requester, m);
      }
      m.set(event.childSessionKey, {
        key: event.childSessionKey,
        ...(event.label ? { label: event.label } : {}),
        runId: event.runId,
        startedAt: Date.now(),
      });
    });

    api.on("subagent_ended", (event) => {
      for (const [requester, m] of subagents) {
        if (m.delete(event.targetSessionKey)) {
          if (m.size === 0) {
            subagents.delete(requester);
          }
          if (keys.get(requester) && !keys.get(requester)?.running) {
            schedule(requester); // a handoff that waited for this sub-agent can go now
          }
        }
      }
    });

    // First turn of the new session: inject the staged note once.
    api.on("before_prompt_build", (_event, ctx) => {
      const key = ctx.sessionKey;
      if (!key || !ctx.sessionId) {
        return;
      }
      const l = readLedger(ledgerFile);
      const item = l.pending[key];
      if (!item || item.oldSessionId === ctx.sessionId) {
        return; // nothing staged, or the reset has not happened yet
      }
      delete l.pending[key];
      writeLedger(ledgerFile, l);
      log.info(`comprex-session: delivered handoff note to ${key}`);
      return { prependContext: item.note };
    });
  },
});
