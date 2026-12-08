import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DEFAULT_CONFIG,
  buildNote,
  messageText,
  promptTokensFromUsage,
  resolveConfig,
  shouldHandoff,
  skipReason,
} from "../src/logic.ts";

const cfg = resolveConfig({ thresholdTokens: 1000, channels: "discord, telegram" });

test("resolveConfig fills defaults and parses lists", () => {
  assert.equal(resolveConfig(undefined).thresholdTokens, DEFAULT_CONFIG.thresholdTokens);
  assert.deepEqual(cfg.channels, ["discord", "telegram"]);
  assert.equal(resolveConfig({ thresholdTokens: -5 }).thresholdTokens, DEFAULT_CONFIG.thresholdTokens);
  assert.equal(resolveConfig({ gatewayUrl: " ws://127.0.0.1:1 " }).gatewayUrl, "ws://127.0.0.1:1");
});

test("prompt tokens = input + cache read + cache write", () => {
  assert.equal(promptTokensFromUsage({ input: 10, cacheRead: 900, cacheWrite: 90 }), 1000);
  assert.equal(promptTokensFromUsage(undefined), 0);
  assert.equal(promptTokensFromUsage({ input: Number.NaN }), 0);
});

test("skip rules", () => {
  const base = { channel: "discord", trigger: "user" };
  assert.equal(skipReason({ ...base }, cfg), "no_session_key");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:subagent:abc" }, cfg), "internal_session");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:cron:job" }, cfg), "internal_session");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:discord:thread:1:2", trigger: "heartbeat" }, cfg), "not_user_turn");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:discord:thread:1:2", prompt: "/new" }, cfg), "slash_command");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:discord:channel:1" }, cfg), "discord_not_thread");
  assert.equal(skipReason({ sessionKey: "agent:main:slack:dm:1", channel: "slack", trigger: "user" }, cfg), "channel_not_enabled");
  assert.equal(skipReason({ ...base, sessionKey: "agent:main:discord:thread:1:2" }, cfg), undefined);
  assert.equal(skipReason({ sessionKey: "agent:main:telegram:dm:1", channel: "telegram", trigger: "user" }, cfg), undefined);
});

test("threshold decision", () => {
  const i = { lastPromptTokens: 1500, running: false, pendingSubagents: 0, consecutive: 0 };
  assert.deepEqual(shouldHandoff(i, cfg), [true, "threshold:1500"]);
  assert.deepEqual(shouldHandoff({ ...i, lastPromptTokens: 999 }, cfg), [false, "below_threshold"]);
  assert.deepEqual(shouldHandoff({ ...i, running: true }, cfg), [false, "turn_running"]);
  assert.deepEqual(shouldHandoff({ ...i, pendingSubagents: 1 }, cfg), [false, "live_subagent"]);
  assert.deepEqual(shouldHandoff({ ...i, consecutive: 3 }, cfg), [false, "max_consecutive_handoffs"]);
  assert.deepEqual(shouldHandoff({ ...i, consecutive: 9 }, resolveConfig({ thresholdTokens: 1000, maxConsecutiveHandoffs: 0 })), [true, "threshold:1500"]);
  assert.deepEqual(shouldHandoff({ ...i, lastPromptTokens: 0, forced: true }, cfg), [true, "forced"]);
  assert.deepEqual(shouldHandoff(i, resolveConfig({ enabled: false })), [false, "disabled"]);
});

test("messageText reads strings and text parts", () => {
  assert.deepEqual(messageText({ role: "user", content: " hi " }), { role: "user", text: "hi" });
  assert.deepEqual(
    messageText({ role: "assistant", content: [{ type: "text", text: "a" }, { type: "tool_use" }, { type: "text", text: "b" }] }),
    { role: "assistant", text: "a\nb" },
  );
  assert.equal(messageText(null), undefined);
});

test("note points at the old session and lists refs, sub-agents and work items", () => {
  const note = buildNote({
    oldSessionId: "old-123",
    sessionKey: "agent:main:discord:thread:1:2",
    title: "Billing page",
    lastPromptTokens: 150000,
    messages: [
      { role: "assistant", text: "Opened https://github.com/acme/web/pull/42 for TASK-7", id: 9 },
      { role: "user", text: "[Replying to: earlier]\n\nship the billing fix, see acme/api#5", id: 8 },
    ],
    subagents: [{ key: "agent:main:subagent:x", label: "run the e2e suite", runId: "r1" }],
    workItemPatterns: ["\\bTASK-\\d+\\b", "(unclosed"],
  });
  assert.match(note, /continues session old-123/);
  assert.match(note, /~150,000 prompt tokens/);
  assert.match(note, /sessionId is "old-123"/);
  assert.match(note, /sessions_history with that sessionKey, sessionId and the hit's messageId/);
  assert.match(note, /Last user message in the old session \(msg 8\): ship the billing fix/);
  assert.doesNotMatch(note, /Replying to/);
  assert.match(note, /msg 9/);
  assert.match(note, /agent:main:subagent:x \(run r1\): run the e2e suite/);
  assert.match(note, /Work item ids seen recently: TASK-7/);
  assert.match(note, /PR\/issue links seen recently: https:\/\/github.com\/acme\/web\/pull\/42/);
  assert.match(note, /Other refs seen recently: acme\/api#5/);
  assert.ok(note.endsWith("just continue the work.]"));
  assert.ok(!note.includes("\u2014"), "no em dashes");
});

test("note is deterministic", () => {
  const input = { oldSessionId: "s", sessionKey: "k", messages: [{ role: "user", text: "x" }] };
  assert.equal(buildNote(input), buildNote(input));
});
