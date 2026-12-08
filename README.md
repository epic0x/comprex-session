# Comprex session

Move a long chat to a fresh session instead of compacting it.

When a chat's last prompt passes a token threshold, the plugin waits until the turn is over, closes the session and opens a new one for the same chat. The old session is kept whole. The first turn of the new session gets a short note that points back to it, so exact details are one history lookup away. The note is built by plain code, with no model call.

The note lists:

- the old session id and how to read it,
- the last user message and the last reply,
- sub-agents the chat started that have not reported back,
- work item ids and PR or issue links seen near the end.

The handoff never runs while a turn is running or while a sub-agent from that chat is still out.

This repo has two plugins and one skill:

- `hermes/session-handoff/`: plugin for Hermes Agent.
- `openclaw/`: plugin for OpenClaw.
- `skills/comprex-session/`: a skill that tells the new session what to check first. It works in both agents.

## Hermes plugin

### What it does

- Hooks `pre_gateway_dispatch`. On the next message after a turn that passed `threshold_tokens`, it resets the session through the same core path as `/new`. The new session gets `parent_session_id` set to the old one.
- Hooks `pre_llm_call`. On the first turn of the new session it adds the note to the prompt, once.
- Reads the size of the last prompt from the session routing index, so it works after a restart.
- Waits while an async sub-agent of that chat is still running, so its result is not dropped.
- Stops after `max_consecutive_handoffs` handoffs in a row (default 3).
- Skips cron, CLI, Discord channels that are not threads, internal events and slash commands.

### What it does not do

- It does not hand off in the middle of a turn. The check runs when the next message arrives.
- It does not write a summary. The note is a pointer, not a recap.
- It does not post anything to the chat.
- It does not move a chat to another platform or machine.

### Install

1. Copy the plugin folder into your Hermes home:

   ```bash
   cp -r hermes/session-handoff "$HERMES_HOME/plugins/session-handoff"
   ```

2. Enable it:

   ```bash
   hermes plugins enable session-handoff
   ```

3. Optional settings, in `config.yaml`:

   ```yaml
   plugins:
     entries:
       session-handoff:
         settings:
           threshold_tokens: 120000
           platforms: [discord, telegram]
           discord_threads_only: true
           max_consecutive_handoffs: 3
           work_item_patterns: ["\\b[A-Z][A-Z0-9]+-\\d+\\b"]
   ```

4. Restart the gateway, or reload plugins when no turn is running:

   ```bash
   HERMES_SRC=<path to the Hermes source> python hermes/session-handoff/scripts/reload_when_idle.py
   ```

   Older Hermes cores have no `reload-plugins` control socket. On those, restart the gateway service when no turn is running.

Older Hermes cores call `pre_gateway_dispatch` callbacks without awaiting them (no `hermes_cli.lifecycle.ainvoke_hook`). The plugin detects this at load time and registers a sync version of the dispatch hook, so the same folder works on both.

To test on one chat, write `{"session_keys": ["<routing key>"]}` to `$HERMES_HOME/session-handoff/force.json`. That chat hands off on its next message.

To check the note on a copy of your state without touching the live one:

```bash
HERMES_SRC=<path to the Hermes source> python hermes/session-handoff/scripts/prove_on_copy.py '<routing key>' --force
```

## OpenClaw plugin

### What it does

- Watches each turn through `before_agent_run`, `llm_output` and `agent_end`. Prompt size is input tokens plus cached tokens from the last model call of the turn.
- When a turn ends over `thresholdTokens`, it waits `idleMs` (default 5 seconds). If no new turn starts, it calls Gateway `sessions.reset` with `expectedSessionId`, so the reset does nothing if the session already changed.
- Tracks sub-agents through `subagent_spawned` and `subagent_ended`. The reset waits until every sub-agent of that chat has ended.
- Injects the note once through `before_prompt_build` on the first turn of the new session.
- Keeps a small ledger under the OpenClaw state folder, so a note staged before a restart is still delivered.
- Stops after `maxConsecutiveHandoffs` handoffs in a row (default 3).
- Skips sub-agent, cron, heartbeat and other internal sessions, slash commands, and Discord channels that are not threads.

### What it does not do

- It does not hand off in the middle of a turn.
- It does not write a summary or call a model.
- It does not post anything to the chat.
- It does not use `sessions.create` successors. It uses a plain guarded reset, so the session key stays the same.
- It does not read sub-agents that were started before the plugin loaded.

### Needs

- OpenClaw 2026.12.5 or later.
- Conversation access. The manifest asks for it (`contracts.conversationAccess: ["read"]`), and you approve it when you enable the plugin. Without that approval, set `plugins.entries.comprex-session.hooks.allowConversationAccess: true`.
- `sessions.reset` needs the `operator.admin` scope. An installed plugin cannot call the Gateway in process unless it is bundled or trusted, so the plugin falls back to the Gateway RPC client, which uses your normal Gateway auth (`gateway.auth.token` or `OPENCLAW_GATEWAY_TOKEN`). Set `gatewayUrl` if your Gateway is not local.

### Install

1. Install the plugin from this folder:

   ```bash
   openclaw plugins install ./openclaw
   ```

2. Enable it and approve its capabilities:

   ```bash
   openclaw plugins enable comprex-session
   ```

3. Optional settings, in `openclaw.json`:

   ```json
   {
     "plugins": {
       "entries": {
         "comprex-session": {
           "enabled": true,
           "config": {
             "thresholdTokens": 120000,
             "channels": ["discord", "telegram"],
             "discordThreadsOnly": true,
             "maxConsecutiveHandoffs": 3,
             "workItemPatterns": ["\\b[A-Z][A-Z0-9]+-\\d+\\b"]
           }
         }
       }
     }
   }
   ```

4. Check it loaded:

   ```bash
   openclaw plugins inspect comprex-session --runtime --json
   ```

## Install the skill

The skill tells the new session what to do first: read the note, check pending sub-agents before redoing work, pull exact details from the old session, and confirm links are still current.

### Hermes

```bash
mkdir -p "$HERMES_HOME/skills/comprex-session"
cp skills/comprex-session/SKILL.md "$HERMES_HOME/skills/comprex-session/SKILL.md"
```

Start a new session. The skill shows up in the skills list.

### OpenClaw

Copy it into your workspace skills folder (highest priority):

```bash
mkdir -p <workspace>/skills/comprex-session
cp skills/comprex-session/SKILL.md <workspace>/skills/comprex-session/SKILL.md
```

Or into the shared skills folder for every agent on the Gateway: `<state-dir>/skills/comprex-session/SKILL.md`. Start a new session to load it.

## Tests

Hermes plugin (Python 3.11 or later, no Hermes install needed):

```bash
cd hermes/session-handoff
python3 -m unittest discover -s tests -v
```

OpenClaw plugin (Node 22.18 or later):

```bash
cd openclaw
npm install
npm run typecheck
npm test
```

## Related work

Several tools already move a long chat to a fresh session instead of summarizing it in place. Amp shipped a manual [Handoff](https://ampcode.com/news/handoff) in 2025 and later [removed it](https://ampcode.com/news/neo) in favor of automatic compaction. For Hermes, [Session Relay](https://github.com/ikuro4kin-dev/hermes-session-relay) resets an idle chat at a context threshold and has the agent write the note. For OpenClaw, [Session Keeper](https://github.com/MoeAisaka/openclaw-session-keeper) and [Core Rotation](https://github.com/who96/openclaw-core-rotation) rotate idle sessions with notes built without a model. Claude Code plugins such as [claude-code-handoff](https://github.com/salmanzafar949/claude-code-handoff), [claude-handoff](https://github.com/REMvisual/claude-handoff) and [anti-compact](https://github.com/joeblackwaslike/anti-compact) replace or block compaction with a handoff file. Comprex session differs mainly in one place: its note lists the sub-agents the chat started that have not reported back, so the new session waits for them instead of starting the same work again.

Snapshots of these projects, with their licences and pinned commits, are in [lib/vendor](lib/vendor/README.md). They are reference only and are not part of the build.

## Licence

MIT. See [LICENSE](LICENSE). Code under `lib/vendor/` keeps its own licence.
