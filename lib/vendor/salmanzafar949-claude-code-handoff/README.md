<p align="center"><img src="assets/icon.png" width="128" alt="handoff"></p>

<h1 align="center">handoff: a better end of context for Claude Code</h1>

<p align="center"><b>86% less context after every clear. 252x smaller. No lost decisions.</b></p>

<p align="center">
  <a href="#benchmarks"><img src="https://img.shields.io/badge/context%20after%20a%20clear-86%25%20less-ff5c8a?style=for-the-badge" alt="86% less context after a clear"></a>
  <a href="#benchmarks"><img src="https://img.shields.io/badge/first%20request-40%25%20fewer%20tokens-ffb347?style=for-the-badge" alt="40% fewer tokens on the first request"></a>
  <a href="#benchmarks"><img src="https://img.shields.io/badge/context-252x%20smaller-6d5bff?style=for-the-badge" alt="252x smaller"></a>
</p>

> ### 86% less context after a clear
> **3,846 tokens** after a takeoff from a handoff, against **26,616** after Claude Code's own
> summary. The context goes from about 968,000 tokens to under 4,000: **252 times smaller**.
> The first request after the clear reads **40% fewer tokens**, and the agent asked the person a
> question after **0 of 8** takeoffs. Measured on 118 real clears: [Benchmarks](#benchmarks).

When a long Claude Code session fills its context, Claude Code replaces the conversation with a
generic summary. Details get lost: which decisions were made, what was verified, what the next step
was.

**handoff** changes who writes that summary. Before the context is full, the agent that did the work
writes a **handoff** file from everything it knows. The context is then cleared to that file, and
the agent **takes off** from it.

| | Normal compaction | With handoff |
|---|---|---|
| Who writes the summary | a generic summariser | the agent that did the work |
| When | after the context is full | at 90% of the compaction point, while the agent still has everything |
| Shape | free text | a fixed template: goal, decisions, done, in progress, next step |
| Kept on disk | no | yes, one Markdown file per handoff |
| Continue in a new session | no | yes, with `/takeoff` |
| Conversation left after the clear (measured, median) | 26,616 tokens | 3,846 tokens |

Measured on 118 clears of a nearly full 1M-token context: see [Benchmarks](#benchmarks).

## Auto-compaction, and what handoff changes

**What auto-compaction is.** Every turn, Claude Code sends the whole conversation to the model. A
context window has a limit, so when the conversation reaches a set point (the auto-compaction
point, a little below the limit) Claude Code stops, asks a model to summarise everything so far, and
replaces the conversation with that summary. You can also start it yourself with `/compact`.

**What goes wrong.** The summary is written at the worst moment, by a general prompt that does not
know what mattered. After it, agents often ask again for things already decided, read the same files
again, or repeat a step that was already done.

**What handoff does to it.**

- **It reads Claude Code's own compaction point** and acts at 90% of it, one step before
  auto-compaction would start. If you switched auto-compaction off, it uses 90% of the full window.
- **It takes over every compaction of the main conversation**, automatic or `/compact`. Whatever
  starts it, the result is a takeoff from a handoff, not the generic summary.
- **It never blocks compaction.** If no handoff can be made, Claude Code's own compaction runs as
  before.

## How it saves tokens

Nothing here is magic; it follows from how a session is billed. Each turn sends the whole context
again, so the cost of a turn grows with the size of the context, and a session that runs near its
limit pays the most for every turn.

1. **The context after the clear is small.** A handoff is asked to stay under about 1,500 words, and
   a takeoff loads at most 24,000 characters of it (about 6,000 tokens). Measured, a takeoff leaves
   a conversation of about 3,800 tokens, where Claude Code's own summary leaves about 26,600. Every
   turn after that starts from this small context, not from a full window.
2. **The clear comes a little earlier.** At 90% of the compaction point, the session spends fewer
   turns at its largest and most expensive size.
3. **Less work is done twice.** This is the largest saving, and the hardest to put a number on. The
   handoff names the decisions, what was verified and the single next step, so the agent does not
   read the same files again or redo finished steps. A re-read of a few large files costs more
   tokens than the whole handoff.
4. **The handoff costs about one answer.** The agent writes it in its normal turn. When the fallback
   has to write it, it does so as a fork of the same conversation, which is served from the prompt
   cache, so the long input is billed at the cached rate.
5. **A new session can start small.** `/takeoff` in a new session loads only the newest handoff.
   You do not have to resume a long transcript to go on with the work.
6. **The transcript is pointed at, never loaded.** The takeoff message gives the path of the full
   transcript on disk. The agent searches it only when it needs an exact detail.

What it does not claim: it does not shrink a turn while the session is still below the trigger.

## Benchmarks

Measured on real work: 255 session transcripts from one developer's computer, four months, a
1M-token context window. 118 clears started from a nearly full context; 8 became a takeoff from a
handoff and 110 used Claude Code's own summary.

| Median | Takeoff from a handoff | Claude Code's summary | Difference |
|---|---:|---:|---:|
| Context before the clear, tokens | 967,819 | 967,837 | |
| Conversation after the clear, tokens | 3,846 | 26,616 | **86% less** |
| How much smaller than before | 252x | 35x | |
| First request after the clear, tokens read | 48,818 | 81,663 | **40% less** |
| Next 20 requests after the clear, tokens read in total | 1,731,711 | 1,969,967 | **12% less** |

- A takeoff leaves 3,136 to 4,217 tokens of conversation, every time. The summary leaves 8,285 to
  211,924, because Claude Code keeps earlier messages beside it.
- The first request also carries what no clear removes (system prompt, tools, memory: about 45,000
  tokens here), so the saving per request is smaller than the saving in the conversation.
- After a takeoff the agent asked the person a question in 0 of 8 clears, and never had to search
  the old transcript. After a summary it asked in 4 of 83.
- The numbers are token counts Claude Code and the API recorded. Nothing is estimated.
- It is not a controlled test, and the takeoff group is small. The limits, the method and every
  table are in [BENCHMARKS.md](BENCHMARKS.md).

Run it on your own sessions; it prints numbers only and sends nothing anywhere:

```bash
node bench/benchmark.mjs
```

## Install

In Claude Code (2.1.275 or later):

```
/plugin install handoff --marketplace salmanzafar949/claude-code-handoff
```

Or by hand:

1. Copy the `handoff/` folder of this repository to `~/.claude/skills/handoff/`.
2. Start Claude Code again.
3. Run `claude plugin list`. It shows `handoff@skills-dir`.

To remove it, uninstall the plugin or delete that folder.

## Use

You do not need to do anything. It works by itself in every session.

Two commands are there when you want them:

| Command | What it does |
|---|---|
| `/handoff` | Write a handoff now, and clear the context to it. |
| `/takeoff` | Continue from this project's newest handoff. Works in a new session too. |

## How it works

1. **It watches the context.** After each turn it compares the context size with Claude Code's own
   auto-compaction point.
2. **At 90% it asks once.** The agent gets one message: finish the step you are on, then write a
   handoff to an exact path, with the template below.
3. **The agent writes the file** with its normal Write tool, and ends its turn.
4. **The context is cleared to that file.** The plugin runs `/compact`, and answers that
   compaction itself. The new context holds one message: "Takeoff", the handoff, and the path of
   the full transcript on disk.
5. **The agent continues** from the handoff's "Next step".

The ask is never queued behind a running turn. It is sent when the turn ends, and a compaction that
comes first cancels it.

### If the agent did not write one in time

A single very long turn can reach the compaction point before the ask is answered. Then:

1. The same model writes the handoff over the same conversation (a fork, served from the prompt
   cache, so it is cheap).
2. If a fork is not possible, the model writes it from the messages that are being compacted.
3. If that fails too, Claude Code's normal compaction runs.

So the worst case is what you have today. The context is never left empty.

## The handoff file

Handoffs are plain Markdown files on your own computer:

```
~/.claude/handoffs/<project>/<time>.md        written by the agent
~/.claude/handoffs/<project>/<time>-auto.md   written by the fallback
```

Each one follows this template:

```markdown
# Handoff
## Goal                 What the person wants, in their own words where they gave them.
## Rules and decisions  Every decision made and every rule set for this work, with the reason.
## Done                 What is finished: commits, files changed, tests run and their results.
## In progress          What was being done at this moment, exactly where it stopped.
## Next step            The single next action, concrete enough to start without asking.
## Open items           Everything else still to do, waiting on the person, or not decided. Risks.
## How to run things    Commands, ports, paths, accounts used, and what must not be done.
## Key files            Paths that matter, one line each on why.
```

Two limits keep a takeoff small:

- The template asks for at most about 1,500 words: state, not history.
- A takeoff loads at most 24,000 characters of a handoff (about 6,000 tokens). The rest stays in
  the file, and the full transcript stays on disk for exact detail.

## Setting

One number, at the top of [`handoff/hooks/register.ts`](handoff/hooks/register.ts):

```ts
const TRIGGER = 0.9   // ask for the handoff at 90% of the auto-compaction point
```

Lower it to hand off earlier. Raise it (up to about 0.97) to use more of the context first; the
higher it is, the more often a long turn reaches compaction before the agent has written its
handoff, and the fallback writes it. Start Claude Code again after a change.

## What the plugin does on your computer

Everything the code in [`handoff/hooks/register.ts`](handoff/hooks/register.ts) does, in full.

**The hooks, and what each one does or changes**

| Hook | What it does | What it changes |
|---|---|---|
| `session.compact` | Answers a compaction of the main conversation with one message: "Takeoff", the handoff and two file paths. Refuses a summary computed ahead of time for the main conversation. | The conversation after a compaction is the handoff, not Claude Code's summary. A subagent's compaction is not touched. If no handoff can be made, Claude Code's own compaction runs. |
| `session.measure` | Reads the size of the context after a turn and compares it with the auto-compaction point. | Nothing. At 90% it sends the one prompt described below. |
| `turn.start`, `turn.complete` | Notes whether a turn of the main conversation is running. | Nothing in the turn. When the turn that wrote the handoff ends, it runs `/compact` once. |
| `tool.call` on `Write` | Looks at the path of a finished `Write` call, to see that the handoff it asked for was written. | Nothing. It never blocks, approves or rewrites a tool call. |
| `prompt.submit` | Drops its own handoff request when that request is out of date. | Nothing in any other prompt: what you type passes as typed. |
| `classic.SessionStart`, `classic.UserPromptSubmit` | Reads the path of the session's transcript file. | Nothing. |

**Commands.** It adds two: `/handoff` and `/takeoff`. It runs one command of Claude Code itself,
`/compact`, once per handoff, when the turn that wrote the handoff has ended. If that command
cannot run, it calls Claude Code's own compaction in its place.

**Prompts it submits.** One, at 90% of the auto-compaction point, at most once per context: "Handoff:
the context is N% full and will be cleared soon. Finish only the step you are on, save anything
durable to memory as you normally do, then write a handoff with the Write tool to exactly this
path", then the path and the template shown under "The handoff file". `/handoff` puts the same text
in the conversation; `/takeoff` puts the newest handoff file in it. It takes no instructions from
any outside source: every word it submits is in `register.ts` or in a handoff file on your disk.

**Model calls.** Only in the fallback, when a compaction comes before a handoff was written: one
call to the model your session already uses, with the same template, to write the handoff.

**Files it writes.** One kind, in one place: `~/.claude/handoffs/<project>/<time>-auto.md`, the
handoff the fallback wrote. (The handoff the agent writes itself, `<time>.md` in the same folder,
is written by the agent's normal `Write` tool.) It reads only the handoff files in that folder. It
does not write or edit any build, start-up, settings or instructions file.

**Network.** None. See [PRIVACY.md](PRIVACY.md).

## What it does not do

- **Subagents** are not touched. They compact as before.
- **Nothing leaves your computer.** Handoff files are local, and the hook calls no outside service.
  The fallback uses the model your session already uses.
- **It does not replace memory.** A handoff carries one session's state across a clear. Facts that
  must last across sessions still belong in your memory files; the ask tells the agent to save those
  first.

## Good to know

- **Early access interface.** This uses Claude Code's hooks module interface for plugins, which can
  change between Claude Code releases. If a release breaks it, normal compaction still runs.
- **The trigger is checked when a turn ends.** A single huge turn can pass the compaction point
  first; the fallback covers that case.
- **No summary ahead of time.** Claude Code can write its summary before the context is full, to
  install it at once later. With handoff that summary would replace the takeoff, so the plugin
  turns it off for the main conversation.
- **Version 0.1.2.** Up to 0.1.1, a handoff the agent wrote itself was saved but not used: the
  context was cleared to Claude Code's summary. The benchmark found it; 0.1.2 fixes it. Update if
  you installed an earlier version.
- **Version 0.1.** It has unit tests and has been run end to end on a real session, but treat it
  as a trial and tell me what breaks.

## Develop

```bash
cd handoff
claude plugin validate .    # checks the manifest, the hooks and the types
claude plugin test .        # 12 tests
```

Layout:

| Path | What it holds |
|---|---|
| `handoff/.claude-plugin/plugin.json` | the plugin's manifest |
| `handoff/hooks/hooks.json` | names the hooks module |
| `handoff/hooks/register.ts` | all of the behaviour, about 290 lines |
| `handoff/types/index.d.ts` | the shape of the state it keeps |
| `handoff/tests/handoff.test.ts` | the tests |
| `.claude-plugin/marketplace.json` | lets `/plugin install` find the plugin in this repository |
| `bench/benchmark.mjs` | the benchmark: reads your own transcripts, prints numbers only |
| `BENCHMARKS.md` | the measured results, the method and the limits |
| `assets/icon.svg`, `assets/icon.png` | the icon |

Issues and pull requests are welcome.

## Licence

MIT. See [LICENSE](LICENSE).
