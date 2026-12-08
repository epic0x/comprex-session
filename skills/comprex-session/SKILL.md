---
name: comprex-session
description: "Use when a chat starts with a session handoff note, or when a long chat should move to a fresh session instead of compacting. Covers what the Handoff agent checks first."
version: 0.1.0
license: MIT
metadata:
  hermes:
    tags: [sessions, context, handoff, compaction]
  openclaw:
    requires: {}
---

# Comprex session

A comprex session is what you get when a long chat moves to a fresh session instead of being compacted. The old session is kept whole. The new session starts with a short note that points back to it. Nothing is summarized by a model, so nothing is lost: the full history is one tool call away.

You are the **Handoff agent** when your first prompt starts with `[System note: Session handoff (comprex session)`. You are the main agent for that chat, not a sub-agent.

## What the note contains

- The old session id and how to read it.
- The last user message and your last reply in the old session.
- Sub-agents and background jobs the chat started that have not reported back.
- Work item ids, PR and issue links seen near the end.

The note is built from the transcript by plain code. Treat it as a pointer, not as the truth.

## First steps as the Handoff agent

1. **Read the note to the end.** Do not reply before you have.
2. **Check every pending sub-agent or background job before you redo anything.** For each one listed, find out if it is still running, finished, or failed. If it is running, wait for it or read its session. If it finished, use its result. Start the work again only if it failed or was stopped, and say so.
3. **Pull exact details from the old session.** When you need an id, a command, a number or a decision, read it from the old session with the history tool. Do not guess and do not rebuild it from memory.
   - Hermes: the history tool (`session_search`) with the `session_id` from the note.
   - OpenClaw: `sessions_search` with the `sessionKey` from the note and a few keywords. Keep hits from the old `sessionId`, then call `sessions_history` with that `sessionKey`, `sessionId` and the hit's `messageId`.
4. **Confirm links and work items are still current.** Open each PR or issue link before you act on it: is it still open, merged or closed? Check that each work item id still has the status you expect. The note shows what was true when the old session ended, not now.
5. **Carry on with the last ask.** Do not announce the handoff unless the user asks. Answer as if the chat never stopped.

## Ask for a handoff by hand

Ask for one when:

- Replies get slow or start to forget early decisions, and the chat is still on the same task.
- You are about to start a long new phase (a big build, a review pass) and the history so far is mostly done work.
- Compaction already ran once and you lost a detail you needed.

Do not ask for one:

- While a turn is still running.
- While a sub-agent or background job from this chat has not reported back. Wait for it first.
- In a sub-agent, cron run or other internal session. Those keep their own lifecycle.

How:

- Hermes with the plugin: add the chat's routing key to `$HERMES_HOME/session-handoff/force.json` as `{"session_keys": ["<key>"]}`. The next message in that chat hands off, with the note.
- OpenClaw with the plugin: call `sessions.reset` with `key`, `reason: "new"` and `expectedSessionId` set to the current session id, so it does nothing if the session already changed.
- Either agent without the plugin: run `/new`, then paste the old session id into your first message so the new session can read it.

## Ideas taken from other projects

Each idea is credited to the project it came from. Their code is in `lib/vendor/` for reference only; see `lib/vendor/README.md` for licences and pinned commits.

- **Hand off only while idle, between turns.** From Session Relay (ikuro4kin-dev/hermes-session-relay) and OpenClaw Session Keeper (MoeAisaka/openclaw-session-keeper).
- **Guarded reset.** The reset names the session it expects and refuses if it changed. From OpenClaw Session Keeper and the OpenClaw `sessions.reset` `expectedSessionId` option.
- **Cap repeated handoffs.** Stop after a few handoffs in a row so a chat that is huge on every turn does not loop. From OpenClaw Core Rotation (who96/openclaw-core-rotation).
- **Never hand off inside a sub-agent or cron run.** From hermes-agent-session-handoff (IRDcode).
- **Point at the full transcript, search it only when needed.** From claude-code-handoff (salmanzafar949) and session-handoff (yuzushi-dev).
- **Check each claim in the note before trusting it.** From Succession (thecontinuitylayer/succession).
- **Keep failed items in the handoff,** so the next session does not repeat a dead end. From handoff-claude-plugin (Navi-20).
- **Each sub-agent keeps its own state.** From auto-handoff (tushar9989).

What is ours: the note lists sub-agents the chat started that have not reported back, and the handoff waits while any of them is still out.
