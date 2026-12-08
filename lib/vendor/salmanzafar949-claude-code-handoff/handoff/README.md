<p align="center"><img src=".claude-plugin/icon.png" width="112" alt="handoff"></p>

<h1 align="center">handoff</h1>

<p align="center"><b>86% less context after every clear. 252x smaller. No lost decisions.</b></p>

Before Claude Code's context fills up, the agent that did the work writes a handoff, the context is
cleared to it, and the agent takes off from it, in place of a generic summary.

## Benchmarks

Measured on 118 real clears of a nearly full 1M-token context:

| Median | Takeoff from a handoff | Claude Code's summary | Difference |
|---|---:|---:|---:|
| Conversation after the clear, tokens | 3,846 | 26,616 | **86% less** |
| How much smaller than before | 252x | 35x | |
| First request after the clear, tokens read | 48,818 | 81,663 | **40% less** |
| Next 20 requests, tokens read in total | 1,731,711 | 1,969,967 | **12% less** |

After a takeoff the agent asked the person a question in 0 of 8 clears. Method and limits:
https://github.com/salmanzafar949/claude-code-handoff/blob/main/BENCHMARKS.md

## Install

```
/plugin install handoff --marketplace salmanzafar949/claude-code-handoff
```

## What the plugin does on your computer

Everything the code in `hooks/register.ts` does, in full.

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

## The handoff file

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

Full description, the setting and how it works:
https://github.com/salmanzafar949/claude-code-handoff
