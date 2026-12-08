# Handoff plugin for Claude Code – keep context after /compact

![tests](https://github.com/Navi-20/handoff-claude-plugin/actions/workflows/test.yml/badge.svg) ![license](https://img.shields.io/badge/license-MIT-blue) ![node](https://img.shields.io/badge/node-%3E%3D18-green)

**Claude Code session handoff and compaction memory:** a Claude Code plugin (hooks + `/handoff` skill) that preserves context across auto-compaction and `/compact`, so Claude remembers the goal, progress and failed attempts instead of forgetting them. The skill also works in Codex, Gemini CLI, Cursor, Copilot, Qwen Code and other agents ([see below](#other-ai-agents-codex-gemini-cli-cursor-copilot-qwen-code-and-more)).

When a long Claude Code conversation is compacted, details get lost and Claude may repeat fixes it already tried. This plugin prevents that. On every compaction it saves a `handoff.md` in your project folder with six sections: goal, current progress, files involved, what changed, what failed and why (each marked `FAILED:`), and next steps. Failed attempts from earlier compactions in the same session are kept. Afterwards, Claude reads the file first, skips anything marked `FAILED:`, and continues from the next steps. Type `/handoff` to write it manually at any time. It adds no extra model calls and needs no npm packages.

## What it does

On every compaction (automatic or manual `/compact`):

1. **Before compacting** – Claude writes its summary as a six-section handoff: Goal, Where things stand, Files involved, What changed, What failed and why (each dead end prefixed `FAILED:` with its reason), What to do next.
2. **After compacting** – the summary is saved to `handoff.md` in the project root, replacing the previous version. If Claude's summary skips any of the six sections, it is still saved, with a note at the top naming the missing sections. Earlier `FAILED:` items from the same session that are missing from the new summary are kept under "Earlier FAILED items (carried over)". A `handoff.md` left over from a different session is replaced, and its `FAILED:` items are not carried into the new task.
3. **When the conversation resumes** – Claude is told to read `handoff.md` first, never retry anything marked `FAILED:`, and continue from "What to do next". If the file was not updated by this compaction (for example the summary was empty), Claude is told not to rely on it instead.

After an automatic compaction Claude continues by itself; after a manual `/compact` it reads the file on your next message (e.g. "continue").

Type `/handoff` at any time to write or update the file manually.

It adds no extra model calls and only writes `handoff.md`. Claude is told to keep passwords, API keys and other secrets out of the summary. If the project is a git repository, you will probably want to add `handoff.md` to `.gitignore`.

## Requirements

- Claude Code
- Node.js 18 or later (the hook scripts run with `node`; no npm packages are needed)
- Works on Windows, macOS and Linux: the test suite passes on all three with Node 18, 20 and 22 (see Testing).

## Install

**From GitHub** (easiest) – in a terminal:
```
claude plugin marketplace add Navi-20/handoff-claude-plugin
claude plugin install handoff@handoff-local
```
then start a **new** session.

**From the zip:**

1. Unzip and put the `handoff-claude-plugin` folder somewhere permanent, e.g. `C:\Users\<you>\handoff-claude-plugin`.
2. In Claude Code:
   ```
   /plugin marketplace add C:\Users\<you>\handoff-claude-plugin
   /plugin install handoff@handoff-local
   ```
   Or from a terminal:
   ```
   claude plugin marketplace add "C:\Users\<you>\handoff-claude-plugin"
   claude plugin install handoff@handoff-local
   ```
3. Start a **new** session. Sessions that were already open don't load the hooks.

Note: only adding the marketplace to `settings.json` by hand is not enough. The plugin must be installed with one of the commands above. Check with `claude plugin list`: `handoff@handoff-local` should show as enabled.

**Check it works:** in a new session, run `/compact`, then send any message. `handoff.md` should appear in the project folder and Claude should read it first.

## Update

Replace the files in your `handoff-claude-plugin` folder with the new version, then reinstall:
```
claude plugin uninstall handoff@handoff-local
claude plugin marketplace update handoff-local
claude plugin install handoff@handoff-local
```
and start a new session. (Claude Code runs a cached copy of the plugin, so editing the folder alone changes nothing.)

## Uninstall

```
claude plugin uninstall handoff@handoff-local
claude plugin marketplace remove handoff-local
```
Existing `handoff.md` files are left in place; delete them if you don't need them.

## Other AI agents (Codex, Gemini CLI, Cursor, Copilot, Qwen Code and more)

The same `/handoff` skill works in most AI coding agents, because they read skills from a shared `.agents/skills/` folder (the [Agent Skills](https://agentskills.io) format). Clone or unzip this folder, then run one of:

```
node scripts/install.js                        # skill for every agent on this computer (~/.agents/skills)
node scripts/install.js --project <your-repo>  # skill in <your-repo>/.agents/skills + the handoff rule in <your-repo>/AGENTS.md
node scripts/install.js --qwen                 # also add automatic hooks for Qwen Code (~/.qwen/settings.json)
node scripts/install.js --cline                # also copy the skill where Cline looks (~/.cline/skills)
```
Add `--dry-run` to see what would change first, and `--uninstall` to remove it again. The installer never overwrites a different skill or your own `AGENTS.md` text, and it leaves a settings file with comments alone.

The `AGENTS.md` rule tells the agent: if `handoff.md` exists, read it first, never retry `FAILED:` items, and update it with the skill before the context runs out. This is what makes agents without compaction hooks use the file.

| Agent | What you get | Status |
|---|---|---|
| Claude Code | Automatic on every compaction + `/handoff` | **Tested live** |
| Qwen Code | Automatic on every compaction (`--qwen`) + skill | Built from Qwen's hook docs (same events as Claude Code); covered by tests, **not yet tested live** |
| Codex CLI, Gemini CLI, Cursor, GitHub Copilot, OpenCode, Kiro, Amp, Roo Code, Zed, Goose, Junie, Windsurf/Devin | Skill (`$handoff` / `/handoff`, or the agent picks it up) + `AGENTS.md` rule | Uses each agent's documented skills folder; not tested live |
| Cline | Skill with `--cline` + `AGENTS.md` rule | Not tested live |
| Aider, Continue | No skills support: add `templates/AGENTS-snippet.md` to your rules file (`read:` in `.aider.conf.yml` for Aider) | Manual |

Why only Claude Code and Qwen Code are automatic: saving the file needs a hook that receives the compaction summary. Codex, Gemini CLI, Cursor and Copilot have compaction hooks, but they do not pass the summary to them, so there the agent writes `handoff.md` itself with the skill.

If you use one of these agents, please [open an issue](https://github.com/Navi-20/handoff-claude-plugin/issues) saying whether it worked.

## Testing

```
node tests/run-all.js
```
(or `npm test`). It runs 109 tests in temporary folders and never touches your own `handoff.md`. To test the installed copy instead of this folder, set `HK_SCRIPTS` to its `scripts` folder first. The same tests run on Windows, macOS and Linux with Node 18, 20 and 22 through `.github/workflows/test.yml` on every push.

## Not included, on purpose

- **History of old handoffs** – each compaction replaces `handoff.md`, so the project folder only ever gets one file. Earlier `FAILED:` items are kept inside it instead.
- **Git status capture** – Claude's summary already lists the files it changed; the plugin does not run git.
- **Restoring after `/clear`** – `/clear` means "start fresh", so the plugin only runs on compaction.

## Files

| File | Role |
|---|---|
| `.claude-plugin/plugin.json` | Plugin name and description |
| `.claude-plugin/marketplace.json` | Lets Claude Code install it from this folder |
| `hooks/hooks.json` | Which script runs at each moment |
| `scripts/pre-compact.js` | Tells Claude to write the summary in the six-section format |
| `scripts/post-compact.js` | Saves the summary to `handoff.md`, keeps old `FAILED:` items |
| `scripts/after-compact.js` | Tells Claude to read `handoff.md` and continue |
| `scripts/common.js` | Shared helpers used by the three scripts |
| `scripts/install.js` | Installs the skill, `AGENTS.md` rule and Qwen hooks for other agents |
| `skills/handoff/SKILL.md` | The manual `/handoff` command (works in any agent that supports skills) |
| `templates/AGENTS-snippet.md` | The handoff rule added to `AGENTS.md` |
| `tests/*.test.js`, `tests/run-all.js` | The test suite (109 tests, no dependencies) |
| `tests/fixtures/reworded-duplicates.md` | A real handoff with reworded duplicate `FAILED:` items, used by the tests |
| `.github/workflows/test.yml` | Runs the tests on Windows, macOS and Linux on GitHub |
| `.github/dependabot.yml` | Keeps the pinned GitHub Actions up to date |
| `package.json`, `package-lock.json` | Lets `npm test` run the tests; no dependencies |
| `.gitattributes` | Keeps line endings the same on every system |
| `SECURITY.md` | What the plugin touches, and how to report a security problem |
| `LICENSE` | MIT license |

## License

MIT - see `LICENSE`.
