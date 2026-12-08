# How it works

Three questions, answered with the code that answers them: where does a Hermes
session actually end, how full is this one right now, and what has to happen for
a continuation to know everything the parent knew.

## 1. Where a session ends

Hermes has two different endings, and which one applies depends on one config
key:

```
compression.enabled: true    ->  compaction fires   at window x threshold
compression.enabled: false   ->  the provider refuses at window - reserved output
```

With compaction on, the session does not stop — it **shrinks**. The live
conversation is replaced by a summary and work continues in a diminished chat.
With compaction off, there is no summary: the request is simply refused.

Either way, that token count is the point past which no more work happens in this
session, so it is the number a context fraction must be measured against.
`session_weight.resolve_wall()` returns it plus which kind it is.

### The threshold is not just your setting

`ContextCompressor._compute_threshold_tokens` applies two floors, mirrored in
`session_weight.compaction_threshold()`:

```python
effective = window - reserved_output
value     = int(effective * threshold_pct)
floored   = max(value, 64_000)                  # MINIMUM_CONTEXT_LENGTH
if floored >= effective:                        # degenerate: unreachable
    return int(effective * 0.85)
return floored
```

And before that, `_effective_threshold_percent` raises the percentage itself for
small windows:

```python
if window and window < 512_000:
    threshold_pct = max(threshold_pct, 0.75)     # raise-only
```

So with `compression.threshold: 0.5`:

| window | effective threshold | wall | note |
|---|---|---|---|
| 1,000,000 | 0.50 | 500,000 | verified against Hermes' log |
| 200,000 | **0.75** | 150,000 | your 0.50 is raised |
| 128,000 | **0.75** | 96,000 | |
| 64,000 | 0.75 → **0.85 of window** | 54,400 | the 64,000 floor would equal the window |

Both were read out of Hermes' source and then re-derived numerically in
`tests/test_session_weight.py::test_threshold_arithmetic`.

### Where the window comes from

Resolution order, most trustworthy first:

1. **`context_length_cache.yaml`**, keyed `model@base_url`. This is what Hermes
   discovered by probing your endpoint. It cannot be wrong about a window it
   measured, and it survives Hermes refactors. A same-model different-endpoint
   entry is accepted as a fallback, taking the smallest such value so the wall is
   never overstated.
2. **`model.context_length`** in `config.yaml` — an explicit user override.
3. **Hermes' own `get_model_context_length()`**, when importable.
4. A conservative default, reported as `default guess` so callers can say so.

A session row does not always carry `base_url` in `model_config`, so the
configured endpoint is used to complete the cache key before any guess. Without
that, a real 1,000,000 window resolved as the 200,000 default and the wall was
understated by 3.3x — measured while building this.

## 2. How full this session is

### Only `active = 1` is context

Hermes' in-place compaction (`hermes_state.py`, `compact_session_in_place`) does
this:

```sql
UPDATE messages SET active = 0, compacted = 1
 WHERE session_id = ? AND active = 1
```

then inserts the compacted set as fresh active rows. Nothing is deleted. The live
context load filters `active = 1`; everything else is history on disk, still
searchable, still recoverable.

So `COUNT(*) FROM messages` is not a measure of anything the model can see.
Measured on real sessions:

| session | rows on disk | live | ratio |
|---|---|---|---|
| A | 3,389 | 832 | 4.0x |
| B | 3,899 | 1,111 | 3.5x |
| C | 1,756 | 537 | 3.1x |
| D | 442 | 442 | 1.0x (never compacted) |

Every false alarm this tool produced came from scoring the left column.

### Tokens, three ways, in order of trust

1. **The provider's own count.** Hermes accumulates `sessions.input_tokens` and
   `api_call_count`. Differencing two samples and dividing by the calls between
   them yields the prompt size of the most recent request — exact, not estimated.
2. **Hermes' own estimator** (`estimate_messages_tokens_rough`), when importable.
   Agreeing with the function that decides when to compact matters more than
   being independently clever.
3. **A local mirror** of that estimator: chars/4 with ceiling division, CJK
   counted at roughly one token per codepoint, a flat per-image cost, plus
   `tool_calls` and reasoning sidecars.

Layer 2 and 3 are both about 28% low, and the reason is structural: tool schemas
ride every request and live in neither the session store nor the message list.
Measured live on one session — 297,239 reported prompt tokens against a 214,715
estimate of the same live set, 0.72x. About 40 tool definitions.

`apply_observation()` closes that gap: on any turn where the API-call counter has
advanced, it takes the provider's figure as truth and stores
`observed - estimated` as this session's overhead. Later turns add that overhead
back. It needs two turns to learn, and the first turn is deliberately
conservative — a tool that overstates fullness would migrate sessions that have
room.

Cost: the token walk is over data already in memory (the hook receives the
conversation), measured at 9–16 ms on 537–844 message sessions, plus one indexed
row lookup.

### Active time, not elapsed time

```python
stamps = [...]  # message timestamps, ordered
active = sum(b - a for a, b in zip(stamps, stamps[1:]) if 0 <= b - a < 600)
span   = stamps[-1] - stamps[0]     # report it, never score it
```

Measured: a session reported a 15.98 hour span of which one gap was 14.43 hours
of the chat asleep. Actual work: 1.55 hours. Scoring the span fires a handoff on
an idle chat, and the user notices before the tool does.

### Compactions, structurally

The naive check is a substring search for the summary marker. Measured in one
real database: **35 tool rows** contain `[CONTEXT COMPACTION` purely because a
session read a file quoting it, and one session scored 3 compactions having never
been compacted. The count inflates itself the moment anyone greps for it.

So: `has_been_compacted` is `COUNT(*) WHERE compacted = 1 > 0` — a typed column,
not text. The number of events is the count of summary rows, matched **anchored
at position 0** and with `role != 'tool'`, because each compaction writes exactly
one summary and earlier summaries are themselves archived by the next pass.

## 3. The gate

```
CTX_GATE_PCT = 0.62
```

No handoff below 62% of the wall, whatever else tripped. Rows, tool calls, hours
and past compactions are proxies for context pressure, invented for tools that
could not measure context directly.

A past compaction is the clearest case. It is a permanent historical fact: scored
as a trigger it fires forever, on a session whose context is now *small* because
it was compacted. The right response to a past compaction is to recover the
dropped rows from disk, not to migrate a session that has room.

Derivation, from re-scoring 21 real firings of the pre-gate detector:

| what fired | live context | % of wall | verdict now |
|---|---|---|---|
| 1,685 rows, 5.2h | 157,759 | 32% | false positive |
| 2,013 rows, 10.8h | 182,171 | 36% | false positive |
| 909 rows, 5.2h | 168,108 | 34% | false positive |
| 844 rows, 4.4h | 336,116 | 67% | justified |
| 403 rows, 4.7h | 316,901 | 63% | justified |

6 of 21 were below 40%. Two were above the gate.

Above the gate, urgency comes from the count: three signals is an offer, 85% of
the wall is an offer regardless of proxies, and 95% skips the anti-nag entirely.

## 4. The export

`dump_parent_session.py` writes five files:

| file | contents | why separate |
|---|---|---|
| `01-user-messages.md` | every user message, verbatim, deduped | the only file that must be read completely |
| `02-decisions.md` | assistant messages > 400 chars | decisions and measurements, no tool chatter |
| `03-full-transcript.txt` | everything, tool payloads clipped per row | measurements often exist ONLY in tool output |
| `04-index.json` | counts, tool census, weight at export | the numbers the continuation must quote back |
| `05-dropped-context.md` | rows compaction removed | nothing else recovers them |

**Deduplication is not cosmetic.** An interrupted turn in the desktop app
re-emits earlier messages under fresh ids, so the tail of a long session repeats
itself. Measured: 61 user rows were 26 distinct messages, each appearing up to
three times. Files 01 and 02 dedupe by exact content hash; 03 keeps every row so
nothing is destroyed.

**File 05 is the Hermes-specific part.** Because compaction archives rather than
deletes, a compacted session still holds its own lost history. Measured: 661 rows
/ 270 KB in one session, 1,219 rows / 1.5 MB in another, and in one case 7 user
messages that no longer existed anywhere in the live context. Those are still the
user's own words and still binding, so file 01 lists them in their own section
headed *"Messages the model can no longer see"*.

## 5. The continuation

### Why it reads the transcript and not just the brief

A brief is a summary written by the agent that is handing off, so it inherits
that agent's blind spots — and those blind spots are what made the session run
long. The transcript has the user's own wording, every "no", every instruction
they had to repeat, and the asks that were quietly dropped.

This failed twice in practice before it was made structural: the seeding prompt
named only the brief, so only the brief was read, and the user had to ask a
second time. `build_seed_prompt()` now names the transcript files explicitly,
states the expected counts from `04-index.json`, and demands them back. A count
that does not match means the read was partial.

### Five things that must be written to the session row

`hermes chat` creates a real session in the same store the desktop app reads, but
five of its properties do not come out right on their own. All five were measured.

| what | why |
|---|---|
| `title` | `hermes sessions rename` strips U+200B–U+200F, which includes ZWNJ — a letter-level character in Persian, Arabic and Urdu. `تست‌های انتقال` was stored `تستهای انتقال`. |
| `model` + `model_config.provider/base_url` | `-m` applies to that process only; the row keeps the config default. There is no `hermes sessions set-model`, and `hermes model` is the global picker. |
| `model_config.max_iterations` | `--max-turns N` on the creating call freezes it at N. 25 is right for reading; it then starves the real work. |
| `end_reason` / `ended_at` | a `hermes chat` run leaves `end_reason='cli_close'`, so the session reads as *ended* in the desktop list. |
| `session_turn_leases` | a leftover lease makes the app believe a turn is still running. |

Everything is read back after writing. A title or model that did not store as
written is reported as a mismatch rather than assumed.

### Why lineage avoids `parent_session_id`

That column marks implementation-detail children. Hermes' listing predicate
(`_LISTABLE_CHILD_SQL`) admits only roots, branch children and reset children:

```sql
(s.parent_session_id IS NULL
 OR <branch marker>
 OR <reset marker>)
```

Measured: **51 of 52** rows carrying `parent_session_id` were invisible to
`hermes sessions list`. A handoff must stay visible, so lineage lives in
`model_config._handoff_from` (plus `_handoff_export` and `_handoff_at`) and in
`handoffs/chains.json`, which also records the weight at migration and whether the
read was verified.

## 6. The plugin

One hook, `pre_llm_call`, fired once per turn from `agent/turn_context.py`. Its
`{"context": ...}` return is injected into the **user message**, not the system
prompt, so prompt caching is untouched.

Three gates before it will speak:

- **Surface.** Nothing fires for `platform in {subagent, cron}`, for a session id
  starting `cron_`, or when `parent_session_id` is set. Those have no user to ask.
- **Band.** One offer per (200 live rows × tenth of the wall) band, with a
  15-minute floor. Above 95% of the wall the band check is skipped.
- **Suppression.** `{"suppressed": true}` in the state entry silences a session
  permanently — set automatically once a handoff for it completes, and settable by
  hand after a proven false positive.

It fails open: any exception returns `None`. A broken watcher must never cost a
turn.

The scorer is imported from the installed skill rather than duplicated in the
plugin, so the CLI and the hook can never disagree about a threshold. If the skill
is absent, the plugin logs once and stays idle.

**A plugin loads once per process.** A fix on disk changes nothing until Hermes
restarts — which is why the installer says so instead of claiming the guard is
live in the chat you are reading.
