import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import entry from "../src/index.ts";

type Handler = (event: any, ctx: any) => any;

function fakeApi(config: Record<string, unknown>, entryFor: () => { sessionId: string } | undefined) {
  const hooks = new Map<string, Handler>();
  const calls: Array<{ method: string; params: any }> = [];
  const logs: string[] = [];
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "comprex-oc-"));
  const api = {
    id: "comprex-session",
    pluginConfig: config,
    logger: { info: (m: string) => logs.push(m), warn: (m: string) => logs.push(`WARN ${m}`) },
    on: (name: string, h: Handler) => hooks.set(name, h),
    runtime: {
      state: { resolveStateDir: () => stateDir },
      agent: { session: { getSessionEntryAsync: async () => entryFor() } },
      gateway: {
        isAvailable: async () => true,
        request: async (method: string, params: any) => {
          calls.push({ method, params });
          return { ok: true };
        },
      },
    },
  };
  return { api, hooks, calls, logs, stateDir };
}

const KEY = "agent:main:discord:thread:1:2";
const ctx = (sessionId: string) => ({
  sessionKey: KEY,
  sessionId,
  agentId: "main",
  channelId: "discord",
  trigger: "user",
});
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function turn(hooks: Map<string, Handler>, sessionId: string, input: number) {
  hooks.get("before_agent_run")!({ prompt: "do the thing" }, ctx(sessionId));
  hooks.get("llm_output")!({ sessionId, usage: { input, cacheRead: 0 } }, ctx(sessionId));
  hooks.get("agent_end")!(
    {
      success: true,
      messages: [
        { role: "user", content: "fix https://github.com/acme/web/pull/7" },
        { role: "assistant", content: [{ type: "text", text: "pushed the fix" }] },
      ],
    },
    ctx(sessionId),
  );
}

test("registers the hooks it needs", () => {
  const { api, hooks } = fakeApi({}, () => undefined);
  entry.register(api as any);
  for (const h of ["before_agent_run", "llm_output", "agent_end", "subagent_spawned", "subagent_ended", "before_prompt_build"]) {
    assert.ok(hooks.has(h), h);
  }
});

test("hands off after an idle turn over the threshold and injects the note once", async () => {
  let current = "old-1";
  const { api, hooks, calls } = fakeApi({ thresholdTokens: 1000, idleMs: 10 }, () => ({ sessionId: current }));
  entry.register(api as any);
  await turn(hooks, "old-1", 1500);
  await wait(60);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "sessions.reset");
  assert.deepEqual(calls[0].params, { key: KEY, reason: "new", agentId: "main", expectedSessionId: "old-1" });
  current = "new-2";
  const first = hooks.get("before_prompt_build")!({ prompt: "next" }, ctx("new-2"));
  assert.match(first.prependContext, /continues session old-1/);
  assert.match(first.prependContext, /acme\/web\/pull\/7/);
  assert.equal(hooks.get("before_prompt_build")!({ prompt: "again" }, ctx("new-2")), undefined);
});

test("stays put below the threshold, while a sub-agent is out, and when a turn starts during the idle wait", async () => {
  const { api, hooks, calls } = fakeApi({ thresholdTokens: 1000, idleMs: 20 }, () => ({ sessionId: "s1" }));
  entry.register(api as any);
  await turn(hooks, "s1", 500);
  await wait(60);
  assert.equal(calls.length, 0, "below threshold");

  hooks.get("subagent_spawned")!({ childSessionKey: "agent:main:subagent:x", runId: "r", label: "e2e" }, { requesterSessionKey: KEY });
  await turn(hooks, "s1", 5000);
  await wait(60);
  assert.equal(calls.length, 0, "sub-agent still running");
  hooks.get("subagent_ended")!({ targetSessionKey: "agent:main:subagent:x", reason: "done" }, {});
  await wait(60);
  assert.equal(calls.length, 1, "goes once the sub-agent reports back");
});

test("a new turn inside the idle window cancels the handoff", async () => {
  const { api, hooks, calls } = fakeApi({ thresholdTokens: 1000, idleMs: 40 }, () => ({ sessionId: "s1" }));
  entry.register(api as any);
  await turn(hooks, "s1", 5000);
  hooks.get("before_agent_run")!({ prompt: "quick follow-up" }, ctx("s1"));
  await wait(80);
  assert.equal(calls.length, 0);
});

test("never touches internal sessions or other channels", async () => {
  const { api, hooks, calls } = fakeApi({ thresholdTokens: 10, idleMs: 5, channels: ["telegram"] }, () => ({ sessionId: "s" }));
  entry.register(api as any);
  await turn(hooks, "s", 5000);
  await wait(40);
  assert.equal(calls.length, 0);
});
