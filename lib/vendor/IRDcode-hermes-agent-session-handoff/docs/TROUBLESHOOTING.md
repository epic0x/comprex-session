# Troubleshooting

Every symptom below has a command that tells you which layer is wrong. Start
with:

```bash
python install.py --check
```

It prints where your Hermes home is, whether the skill and plugin are installed,
whether the plugin is enabled, and then runs the scorer against your newest
session.

---

## The offer never appears

**Restart Hermes.** Plugins are discovered once per process, so a freshly
installed plugin is not active in the desktop app or the gateway until they are
restarted. The chat you are reading right now will never see it.

```bash
python install.py --check          # "enabled  yes" ?
```

If `enabled` says NO, `plugins.enabled` in `config.yaml` does not list
`session-weight-watch`. Fix it with Hermes rather than by hand:

```bash
hermes config get plugins.enabled
hermes config set plugins.enabled '["session-weight-watch"]'    # plus any others
```

If it says yes, is restarted, and still silent, the session is probably below the
gate — which is the correct behaviour. Confirm:

```bash
python "$HERMES_HOME/skills/productivity/long-session-handoff/scripts/session_weight.py" --list
python "$HERMES_HOME/skills/productivity/long-session-handoff/scripts/session_weight.py" --session-id <id>
```

`VERDICT STAY HERE (below gate …)` means it measured your session and decided it
has room. That is the whole point of the gate.

Other reasons it stays quiet, all deliberate:

- The session already got an offer in this band (200 live rows × tenth of the
  wall) or within the last 15 minutes.
- The session is marked `suppressed` — see below.
- It is a subagent, a cron run, or a delegated child.

## It fired and the numbers look wrong

Verify before acting. The notice is a measurement, and measurements have bugs —
this one shipped three.

```bash
python "$SKILL_DIR/scripts/session_weight.py" --session-id <id>
```

Read the WINDOW block first. `(source default guess)` means the real window was
never found, so the wall is probably understated and the percentage overstated.

Fix it by giving the window explicitly:

```bash
hermes config set model.context_length 1000000
```

or check why the cache missed:

```bash
# The cache is keyed model@base_url, trailing slash stripped.
cat "$HERMES_HOME/context_length_cache.yaml"
hermes config get model.base_url
```

## "context 150% of wall"

The wall is wrong, not your session. Almost always the window resolved to the
200,000 default while your model actually has a much larger one — check
`(source …)` in the WINDOW block. See above.

## The percentage jumps up sharply after one turn

Expected, once. The first measurement in a session is a chars/4 estimate, which
runs about 28% low because tool schemas are not in the session store. As soon as
two turns have been observed, the provider's own `prompt_tokens` takes over and
the number corrects upward. `token source` in the report tells you which you are
looking at:

```
token source     estimate:hermes                  <- first turn, conservative
token source     provider (usage delta)           <- corrected
token source     estimate:hermes+observed overhead  <- corrected, carried forward
```

## Stop it flagging one particular session

Add `suppressed` to that session's entry in
`<hermes home>/runtime/session-weight-watch.json`:

```json
{
  "20260101_120000_abc123": {
    "suppressed": true,
    "why": "false positive: window resolved as a guess"
  }
}
```

The watcher checks that before any band or cooldown logic. `handoff.py` sets it
automatically for a parent once its handoff completes, so a moved session is not
offered a migration it already had.

To stop it everywhere:

```bash
hermes config set plugins.enabled '[]'      # or drop just this one from the list
```

## `state.db not found`

```bash
echo "$HERMES_HOME"
python -c "import os,sys;print(os.environ.get('HERMES_HOME') or ('%LOCALAPPDATA%/hermes' if sys.platform=='win32' else '~/.hermes'))"
```

The scripts resolve the home exactly as Hermes does: `HERMES_HOME` first, then
the platform default (`%LOCALAPPDATA%\hermes` on Windows, `~/.hermes` elsewhere).
If you run Hermes with a profile, pass it:

```bash
python "$SKILL_DIR/scripts/session_weight.py" --profile work --list
python "$SKILL_DIR/scripts/dump_parent_session.py" <id> --profile work
```

A profile store lives at `<home>/profiles/<name>/state.db`. If that path does not
exist, the profile name is wrong — `--profile` never falls back to the default
store, deliberately, because silently measuring the wrong store is worse than an
error.

## `no such table: sessions` / an empty database appears

You are building the sqlite URI by hand somewhere. `f"file:{path}?mode=ro"`
truncates at a `#` in the path, and sqlite then **creates** an empty database at
the truncated name. Reproduced on Windows with a directory named `hh probe#1`.

Use `Path(p).as_uri() + "?mode=ro"`, which is what `session_weight.db_uri()`
does. There is a regression test for it in `tests/test_session_weight.py`.

## `UnicodeEncodeError` after the export files were written

An old bug, fixed. Every entry point now calls
`sys.stdout.reconfigure(encoding="utf-8")`. If you see it in a fork or an older
copy, the crash comes from printing a non-Latin session title on a legacy Windows
code page — the files were written correctly and only the summary died. Workaround
for any script that lacks the guard:

```bash
PYTHONIOENCODING=utf-8 python <script> ...
```

## A folder called `default` (or `work`) appeared

An old bug, fixed. The exporter parsed positional arguments after stripping
flags, so `dump_parent_session.py <id> --profile default` used `default` as the
output directory. It uses `argparse` now. Delete the stray folder.

## The continuation opens and looks dead / says it ended

`hermes chat` leaves `end_reason='cli_close'` on the row it created.
`handoff.py` clears `end_reason` and `ended_at` and deletes any stale
`session_turn_leases` row. If you created the child by hand:

```python
import sqlite3
w = sqlite3.connect(db, timeout=20)      # writable, NOT mode=ro
w.execute("update sessions set end_reason=NULL, ended_at=NULL where id=?", (child,))
w.execute("delete from session_turn_leases where conversation_id=?", (child,))
w.commit()
```

## The continuation is on the wrong model

`-m` on `hermes chat` does not persist. Read the row back and write it:

```python
import sqlite3, json
w = sqlite3.connect(db, timeout=20)
mc = json.loads(w.execute("select model_config from sessions where id=?", (child,)).fetchone()[0] or "{}")
mc.update({"model": "<parent's exact model string>",
           "provider": "<parent's provider>",
           "base_url": "<parent's base_url>",
           "max_iterations": 120})
w.execute("update sessions set model=?, model_config=? where id=?",
          (mc["model"], json.dumps(mc), child))
w.commit()
print(w.execute("select model from sessions where id=?", (child,)).fetchone())
```

Copy the parent's exact strings rather than typing a model name from memory: a
wrong provider prefix silently falls back to the config default.

## The continuation stops mid-task

Its `max_iterations` is the seeding budget. `--max-turns N` on the creating call
freezes `max_iterations = N` on the row, and 25 is a read-and-report budget.
`handoff.py --work-turns 120` handles it; by hand, patch `model_config` as above.

## A Persian/Arabic title lost its half-space

`hermes sessions rename` strips U+200B–U+200F, and ZWNJ (U+200C) is in that
range. Write the title directly and read it back:

```python
want = "تست\u200cهای انتقال — ادامه ۲"
w.execute("update sessions set title=?, title_source='user' where id=?", (want, sid))
w.commit()
assert w.execute("select title from sessions where id=?", (sid,)).fetchone()[0] == want
```

`handoff.py` does this and reports a mismatch if the value did not store.

## `handoff.py` cannot find `hermes`

It needs the launcher on PATH to create a session, or `hermes_cli` importable by
the interpreter running it. Either run it with Hermes' own Python:

```bash
"$HERMES_HOME/hermes-agent/venv/bin/python" "$SKILL_DIR/scripts/handoff.py" <id>
# Windows: "$HERMES_HOME/hermes-agent/venv/Scripts/python.exe"
```

…or add `hermes` to PATH. The export and the measurement work with any Python 3.8+.

## `handoff.py` refuses with "Below the handoff gate"

Working as intended: the session still has room. It prints how much headroom
would be abandoned. If you have another reason to move (topic change, a model
switch, wanting a clean thread), `--force` overrides it and the chain log records
`"forced": true`.

## Nothing is in `05-dropped-context.md`

The session was never compacted, so there is nothing to recover. Check:

```bash
python "$SKILL_DIR/scripts/session_weight.py" --session-id <id> --json | grep -E "archived_rows|compactions"
```

`archived_rows: 0` means no compaction has happened. Note that rows can also be
archived by `/undo` or a rewind (`active = 0, compacted = 0`); only `compacted = 1`
rows go into file 05.

## The tests fail on my machine

Run them individually and read the FAIL lines — each one names what it got and
what it wanted:

```bash
python tests/test_session_weight.py
python tests/test_handoff.py
python tests/test_compat.py
```

A failure in `test_threshold_arithmetic` most likely means a Hermes release moved
the compaction arithmetic. That is the bug report that helps most: include your
`compression:` block and the output of `session_weight.py --session-id <id> --json`.

`test_compat.py` re-runs the other two suites under every Python it finds on your
PATH. Set `HANDOFF_NO_RECURSE=1` to skip that part.
