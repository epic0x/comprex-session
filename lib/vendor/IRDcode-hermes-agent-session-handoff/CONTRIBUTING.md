# Contributing

Bug reports are the most useful contribution, especially **"the numbers were wrong
on my setup."** Include the output of:

```bash
python "$SKILL_DIR/scripts/session_weight.py" --session-id <id> --json
```

That is safe to share — it contains counts, token totals, model and provider names,
and setting *names*, but no message content. Files under `handoffs/` are not safe
to share.

## Before opening a PR

Run all three suites:

```bash
python tests/test_session_weight.py    # arithmetic, the gate, the three traps
python tests/test_handoff.py           # export, naming, plugin hook, chain log
python tests/test_compat.py            # syntax floor, entry points, other Pythons
```

CI runs them on Linux, macOS and Windows against Python 3.8, 3.11 and 3.13, plus a
real install/uninstall cycle against an empty `HERMES_HOME`.

## What this project holds itself to

**Every number in the docs is measured, and the measurement is named.** Not "much
larger", but "2 to 4 times, worst case 3,389 rows on disk against 832 live". If you
add a claim, add the way you established it. If you change a threshold, change the
justification with it.

**No new dependencies.** Standard library only, Python 3.8+. The tool has to run
under whatever Python is on a user's PATH, which is frequently older than the one
Hermes bundles.

**Hermes internals are optional, never required.** `session_weight.py` prefers
Hermes' own token estimator and window resolution when importable and falls back to
a local mirror otherwise. A top-level `import agent.*` would break every CLI
invocation that runs under a system Python. `test_compat.py` enforces this by
parsing the AST.

**Read-only by default.** The session store is opened `mode=ro` for every
measurement. The only writes are the continuation's own row during a handoff the
user asked for, plus this tool's own state files. If you add a write, document it in
`SECURITY.md` in the same PR.

**Fail open.** A broken measurement must never cost a turn. The plugin returns
`None` on any exception, and `tests/test_handoff.py::test_plugin_fails_open` asserts
it.

**Do not change the user's Hermes settings.** The installer adds one entry to
`plugins.enabled`, through `hermes config set`. Compression settings are never
touched: this tool hands a session off before the limit, it does not change what
happens at the limit.

## Where things live

```
skill/long-session-handoff/
  SKILL.md                     the procedure the model follows
  scripts/session_weight.py    measurement + the thresholds (single source of truth)
  scripts/dump_parent_session.py   the five-file export
  scripts/handoff.py           the whole handoff, one command
plugin/session-weight-watch/   the pre_llm_call hook; imports the scorer above
install.py                     install / uninstall / check
tests/                         three suites, no pytest, no network
docs/                          how it works, troubleshooting, translations
```

**Thresholds live in `session_weight.py` only.** The plugin imports them rather
than restating them, because two copies of a threshold is how a tool starts lying
about its own behaviour. If you add one, add it there.

## Translations

`docs/README.*.md` mirror the English README. Five languages are maintained
(English, 简体中文, 日本語, Español, فارسی) — deliberately few, because a stale
translation is worse than a missing one. If you change a measured number in
`README.md`, change it in all five or say in the PR which ones you could not.

New languages are welcome if you can keep them current. Translate meaning, not word
order; keep the code blocks and file paths identical to English so a reader can
follow the commands regardless of the prose.

## Reporting a Hermes behaviour change

If a Hermes release moves the compaction arithmetic, `test_threshold_arithmetic`
will fail. That is the highest-value report in this repo. Include:

- your `compression:` block from `config.yaml`
- the `WINDOW` and `WALL` sections of `session_weight.py --session-id <id>`
- the line Hermes itself logged when it compacted, from `<hermes home>/logs/agent.log`
  (grep for `>= ` and `threshold`)

That last line is the ground truth the arithmetic is checked against.
