# Working rules for this repository

handoff is a Claude Code plugin: before the context fills up, the agent writes a handoff file, the context is
cleared to it, and the agent continues from it. Read `.memory/MEMORY.md` first when that folder exists: it holds
the current state, the open items and the facts learned so far. Update it when a piece of work is finished.

## Git

- **Commit locally; the maintainer pushes.** Do not push.
- **No attribution trailers** in commits or pull requests: no `Co-Authored-By`, no "Generated with".
- **Commit author** is the maintainer's GitHub no-reply address. Never put a private email in this repository.
- Commit messages say what changed, why, what was checked, and what was NOT checked.

## Before a change is called done

- `cd handoff && claude plugin test .` passes (12 tests), and `claude plugin validate .` passes.
- A fix has a test that fails without it.
- Say plainly what was seen in a real session and what was only tested. Never write "works" for a path that was
  not run.
- A version change is made in both `handoff/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`.
- The numbers in `README.md`, `handoff/README.md` and `BENCHMARKS.md` are the same numbers. Change them
  together, and only from a real run of `node bench/benchmark.mjs`.

## The plugin's code

- All behaviour is in `handoff/hooks/register.ts`. Keep it simple, in one place, with no packages.
- **Never leave the context empty.** Anything that fails falls back to Claude Code's own compaction.
- **Subagents are not touched.**
- **Nothing leaves the computer.** No network call, no telemetry. `PRIVACY.md` must stay true.
- A plugin's own `$.session.compact()` does not pass through its own `session.compact` hook. The clear is
  started with `$.command.run({ command: 'compact' })`. Do not change this back.
- The hooks module interface is early access. Check the type reference before using a call, not memory.
- When the code starts to do something new (a hook, a command, a prompt, a file it writes), add it to
  "What the plugin does on your computer" in both READMEs.

## Benchmarks

- Numbers come from the transcripts on disk, as Claude Code and the API recorded them. Nothing is estimated.
- The script prints numbers only. No text of a session, a summary or a handoff goes into this repository, and
  no customer or project name from a transcript.
- Keep the limits next to the numbers: it is not a controlled test, the takeoff group is small, weekly usage is
  reasoned from the tokens and not measured.
- Quality is reported by its signs (questions asked, transcript searches, files read again), with their
  numbers. Do not write that quality is "not measured".

## Public text (README, About line, Hacker News, LinkedIn, images)

- **The headline is "86% less context after a clear".** Keep it at the top of the README, in the About line
  and on cards. Say "less context", not "fewer tokens": the first request reads 40% fewer.
- **Explain the saving simply:** every request sends the whole context again, so a smaller context after a
  clear is paid back on every turn, and a long session uses less of the weekly usage limit.
- Plain English, short sentences, results and not technique talk. No claim that was not measured.
- **Images:** look at the rendered image before it is used. Every text must sit inside its box and inside the
  margins.
- **Posting in the maintainer's name** (Hacker News, LinkedIn, X, GitHub settings) only when asked for that post. Never
  ask anybody to upvote.

## Things not to do

- Do not rename the plugin or the repository: the install line carries the name.
- Do not put a `CLAUDE.md`, `AGENTS.md`, script or package file inside `handoff/`: the plugin directory
  refuses them. These two files live at the repository's root only.
- Do not install the plugin from GitHub on a computer where a development copy is already loaded: a second
  copy would run every hook twice.
