#!/usr/bin/env python3
"""Measure how heavy a Hermes Agent session has become.

Reads the session store (``state.db``) and scores the session against the
handoff thresholds. Designed to be called three ways:

  * as a library, by the ``session-weight-watch`` plugin (once per turn)
  * as a CLI, by the ``long-session-handoff`` skill (full report)
  * by ``handoff.py``, to record the weight at the moment of migration

    python session_weight.py --session-id <id> [--json]
    python session_weight.py --explain
    python session_weight.py --list

Nothing here writes to the session store. Every failure is soft: a broken
measurement must never break a turn.

WHY THE NUMBERS HERE ARE NOT THE OBVIOUS ONES
---------------------------------------------
Hermes compacts a session IN PLACE. The pre-compaction rows stay in
``state.db`` with ``active = 0, compacted = 1`` — searchable and recoverable,
but no longer sent to the model. So:

  * ``COUNT(*) FROM messages`` counts history that is NOT in context.
    Measured on real sessions, that is 2-4x the live set (worst case 4.0x),
    which is why row counts alone produce phantom "this chat is heavy" alerts.
    Everything below counts ``active = 1`` only.
  * A past compaction is not evidence that a handoff is due now. It is
    evidence that context was *already* reclaimed. The right response is to
    recover the dropped rows from disk, not to migrate a session with room.

Both traps were live bugs in the first version of this tool.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

# --------------------------------------------------------------- thresholds
# The context signal is a fraction of THE WALL THIS SESSION ACTUALLY HITS —
# the token count at which Hermes compacts (or, with compression disabled, at
# which the provider refuses the request). Because every threshold is a
# fraction, they re-scale themselves on any model, provider and window size:
# nothing here needs per-machine tuning.

CTX_HARD_PCT = 0.85      # >= this share of the wall -> hand off now
CTX_SOFT_PCT = 0.62      # >= this share counts as one weight signal
CTX_CRITICAL_PCT = 0.95  # >= this share -> ignore the anti-nag, say it every turn

# THE GATE. No handoff is offered below this share of the wall, no matter how
# many other signals trip.
#
# Derived by re-scoring 21 real firings of the pre-gate detector: 6 of them sat
# below 40% of the wall (lowest: 27%). One had 1,685 rows and 5.2 active hours
# while its LIVE context was 157,759 of a 500,000 wall — 32%. Migrating there
# would have thrown away ~340,000 tokens of paid-for headroom and forced the
# continuation to spend ~25,000 re-learning what the parent already knew.
#
# Rows, tool calls, hours and past compactions are PROXIES for context
# pressure, invented for tools that could not measure context directly. Here it
# can be measured, so they no longer vote on WHETHER to move — only on how
# urgent it is once context itself says moving is due.
CTX_GATE_PCT = CTX_SOFT_PCT

MSG_THRESHOLD = 400        # LIVE rows (active = 1), not rows on disk
TOOLCALL_THRESHOLD = 250
HOURS_THRESHOLD = 4.0      # ACTIVE hours (gaps < 10 min summed), never span
SCORE_TO_FIRE = 3

IDLE_GAP_SECONDS = 10 * 60  # a gap this long or longer is not working time

# Hermes' own compaction arithmetic, mirrored so this module agrees with the
# runtime even when the runtime cannot be imported. Verified against
# agent/context_compressor.py and agent/model_metadata.py on 0.20.x, and
# re-verified live: window 1,000,000 + threshold 0.50 -> 500,000, which is the
# exact figure Hermes logged when it compacted ("~501,079 tokens >= 500,000
# threshold (ctx 1,000,000)").
DEFAULT_THRESHOLD_PCT = 0.50
SMALL_CTX_WINDOW_LIMIT = 512_000    # windows under this get a threshold floor
SMALL_CTX_THRESHOLD_PCT = 0.75      # ...of this
MINIMUM_CONTEXT_LENGTH = 64_000     # threshold floor in tokens
MIN_CTX_TRIGGER_RATIO = 0.85        # degenerate-window fallback
DEFAULT_WINDOW = 200_000            # only when nothing else is knowable

TIER_ROWS = 200            # re-offer after this many more live rows
TIER_PCT_BANDS = 10        # ...or when context crosses another 1/10th of the wall
REOFFER_COOLDOWN_S = 900   # ...but never twice inside 15 minutes

# Compaction summaries are written by the runtime with this exact prefix. Rows
# are matched anchored at position 0 and never by substring: search for the
# marker anywhere and it matches the agent's own tool output the moment anyone
# greps for it, and the count inflates itself. Measured: 35 tool rows in a real
# database contain "[CONTEXT COMPACTION" purely because a session read a file
# that quotes it.
COMPACTION_PREFIX = "[CONTEXT COMPACTION"


# ------------------------------------------------------------------- paths
def hermes_home(profile=None):
    """Resolve the Hermes home directory the same way Hermes does.

    ``HERMES_HOME`` wins (that is how profiles and containers relocate the
    store), then the platform-native default. A profile name resolves to
    ``<home>/profiles/<name>``, matching hermes_constants.get_hermes_home().
    """
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        base = Path(env)
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = (Path(local) if local else Path.home() / "AppData" / "Local") / "hermes"
    else:
        base = Path.home() / ".hermes"
    if profile:
        return base / "profiles" / profile
    return base


def db_path(profile=None):
    return hermes_home(profile) / "state.db"


def db_uri(path):
    """Read-only sqlite URI for *path*.

    ``Path.as_uri()`` percent-encodes, which matters more than it looks: a
    home directory containing ``#`` (or a space, or non-ASCII) silently
    truncates a hand-built ``file:{path}?mode=ro`` string at the fragment
    marker, and sqlite then CREATES an empty database at the truncated name
    and reports "no such table". Measured on Windows with a directory named
    ``hh probe#1``: hand-built URI failed, ``as_uri()`` worked.
    """
    return Path(path).as_uri() + "?mode=ro"


def connect(profile=None, path=None, timeout=5.0):
    """Open the session store read-only, or return None."""
    target = Path(path) if path else db_path(profile)
    if not target.exists():
        return None
    try:
        con = sqlite3.connect(db_uri(target), uri=True, timeout=timeout)
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        return None


def runtime_dir(profile=None):
    return hermes_home(profile) / "runtime"


def handoff_dir(profile=None):
    return hermes_home(profile) / "handoffs"


# ------------------------------------------------------------------ config
def _yaml_load(path):
    """Parse enough of config.yaml to read scalar settings. Never raises.

    PyYAML is used when importable (it ships with Hermes). The fallback is a
    deliberately small indentation walker for ``key: value`` scalars, so this
    module keeps working under a bare system Python that has no PyYAML — which
    is exactly the interpreter a plugin-less CLI invocation tends to get.
    """
    try:
        import yaml  # type: ignore
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        return data if isinstance(data, dict) else {}
    except ImportError:
        pass
    except Exception:
        return {}

    out = {}
    stack = [(-1, out)]
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.rstrip("\n").rstrip("\r")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                if line.lstrip().startswith("- "):
                    continue  # sequences are not needed by any caller here
                indent = len(line) - len(line.lstrip())
                if ":" not in line:
                    continue
                key, _, value = line.strip().partition(":")
                key, value = key.strip(), value.strip()
                if value and value[0] in "#":
                    value = ""
                value = value.split(" #", 1)[0].strip()
                while stack and indent <= stack[-1][0]:
                    stack.pop()
                parent = stack[-1][1] if stack else out
                if value == "":
                    child = {}
                    parent[key] = child
                    stack.append((indent, child))
                else:
                    parent[key] = _coerce(value)
    except OSError:
        return {}
    return out


def _coerce(text):
    low = text.strip().strip('"').strip("'")
    if low.lower() in ("true", "yes", "on"):
        return True
    if low.lower() in ("false", "no", "off"):
        return False
    if low.lower() in ("null", "none", "~", ""):
        return None
    try:
        if re.fullmatch(r"-?\d+", low):
            return int(low)
        if re.fullmatch(r"-?\d*\.\d+", low):
            return float(low)
    except (TypeError, ValueError):
        pass
    return low


def load_config(profile=None):
    """Hermes config.yaml as a dict (empty when absent or unreadable)."""
    path = hermes_home(profile) / "config.yaml"
    if not path.exists():
        return {}
    return _yaml_load(path)


def _dig(mapping, *keys, **kw):
    default = kw.get("default")
    cur = mapping
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur if cur is not None else default


# ------------------------------------------------------------ token counting
_CJK_DENSE_RE = re.compile(
    "[\u1100-\u11ff\u2e80-\u9fff\ua960-\ua97f\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]"
)
_CHARS_PER_TOKEN = 4


def _estimate_text(text):
    """Local mirror of Hermes' estimate_tokens_rough (ceiling division, CJK-aware)."""
    if not text:
        return 0
    text = str(text)
    if text.isascii():
        return (len(text) + 3) // _CHARS_PER_TOKEN
    dense = len(text) - len(_CJK_DENSE_RE.sub("", text))
    if not dense:
        return (len(text) + 3) // _CHARS_PER_TOKEN
    sparse = len(text) - dense
    return dense + ((sparse + 3) // _CHARS_PER_TOKEN)


def _estimate_messages_local(messages):
    """Fallback estimator: chars/4 + per-message overhead, sidecars included."""
    total = 0
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            total += _estimate_text(content) + 10
        elif isinstance(content, list):
            # Multimodal: text parts by length, images at a flat cost matching
            # Hermes' own per-image charge.
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("image_url", "image"):
                    total += 1500
                else:
                    total += _estimate_text(part.get("text") or "")
            total += 10
        else:
            total += 10
        for call in msg.get("tool_calls") or []:
            total += _estimate_text(str(call))
        rc = msg.get("reasoning_content")
        if isinstance(rc, str) and rc.strip():
            total += _estimate_text(rc)
        elif msg.get("reasoning"):
            total += _estimate_text(str(msg["reasoning"]))
    return total


def estimate_messages(messages):
    """Token estimate for a message list. (tokens, source)

    Hermes' own estimator is preferred when importable — it is the function the
    runtime uses to decide when to compact, so agreeing with it matters more
    than being independently clever. The local mirror keeps this module working
    when Hermes is not on ``sys.path`` (a bare CLI run, a different venv).
    """
    try:
        from agent.model_metadata import estimate_messages_tokens_rough  # type: ignore
        return int(estimate_messages_tokens_rough(messages)), "hermes"
    except Exception:
        return _estimate_messages_local(messages), "local"


# ------------------------------------------------------------------- window
def resolve_window(model, base_url="", profile=None, config=None):
    """The model's context window in tokens. (window, source)

    Resolution order, most trustworthy first:

    1. ``context_length_cache.yaml`` keyed ``model@base_url`` — what Hermes
       actually discovered by probing this endpoint. It cannot be wrong about a
       window it measured, and it survives Hermes refactors.
    2. ``model.context_length`` in config.yaml — an explicit user override.
    3. Hermes' own resolution chain, when importable.
    4. ``DEFAULT_WINDOW``, reported as a guess so callers can say so.
    """
    cfg = config if config is not None else load_config(profile)

    # A session row does not always carry base_url in model_config (measured:
    # some rows have only model/provider), and the cache is keyed
    # ``model@base_url``. Fall back to the configured endpoint, then to a
    # model-name match against any endpoint, before guessing.
    if not base_url:
        base_url = _dig(cfg, "model", "base_url", default="") or ""

    cache_path = hermes_home(profile) / "context_length_cache.yaml"
    if cache_path.exists():
        cache = _dig(_yaml_load(cache_path), "context_lengths", default={}) or {}
        if isinstance(cache, dict):
            key = "%s@%s" % (model, (base_url or "").rstrip("/"))
            for candidate in (key, model):
                value = cache.get(candidate)
                if isinstance(value, int) and value > 0:
                    return value, "context_length_cache.yaml"
            # Same model, different endpoint: still far better than a guess.
            # Take the smallest such window so the wall is never overstated.
            matches = [
                v for k, v in cache.items()
                if isinstance(v, int) and v > 0
                and isinstance(k, str) and k.split("@", 1)[0] == model
            ]
            if matches:
                return min(matches), "context_length_cache.yaml (other endpoint)"

    override = _dig(cfg, "model", "context_length")
    if isinstance(override, int) and override > 0:
        return override, "config model.context_length"

    try:
        from agent.model_metadata import get_model_context_length  # type: ignore
        window = int(get_model_context_length(model or "", base_url=base_url))
        if window > 0:
            return window, "hermes resolution"
    except Exception:
        pass

    return DEFAULT_WINDOW, "default guess"


def effective_threshold_pct(window, threshold_pct):
    """Hermes' small-context threshold floor (raise-only)."""
    if window and window < SMALL_CTX_WINDOW_LIMIT:
        return max(threshold_pct, SMALL_CTX_THRESHOLD_PCT)
    return threshold_pct


def compaction_threshold(window, threshold_pct, max_tokens=None):
    """The token count at which Hermes compacts this session.

    Mirrors ContextCompressor._compute_threshold_tokens: percentage of the
    effective input budget, floored at MINIMUM_CONTEXT_LENGTH, with the
    degenerate case (floor >= window) falling back to a ratio of the window so
    a small local model still uses most of its budget before compacting.
    """
    effective = window - (max_tokens or 0)
    if effective <= 0:
        effective = window
    pct_value = int(effective * threshold_pct)
    floored = max(pct_value, MINIMUM_CONTEXT_LENGTH)
    if effective > 0 and floored >= effective:
        return max(1, min(int(effective * MIN_CTX_TRIGGER_RATIO), effective - 1))
    return floored


def resolve_wall(model, base_url="", profile=None, config=None, max_tokens=None):
    """Where this session ends, and why. (wall, kind, detail)

    ``kind`` is ``"compact"`` when Hermes will compact (history is summarised
    in place; the old rows stay on disk) or ``"provider"`` when compression is
    disabled and the provider will simply refuse the request instead.
    """
    cfg = config if config is not None else load_config(profile)
    window, wsource = resolve_window(model, base_url, profile, cfg)

    enabled = _dig(cfg, "compression", "enabled", default=True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in ("true", "1", "yes", "on")

    raw_pct = _dig(cfg, "compression", "threshold", default=DEFAULT_THRESHOLD_PCT)
    try:
        threshold_pct = float(raw_pct)
    except (TypeError, ValueError):
        threshold_pct = DEFAULT_THRESHOLD_PCT
    if threshold_pct > 1:            # someone wrote 50 instead of 0.50
        threshold_pct = threshold_pct / 100.0
    pct = effective_threshold_pct(window, threshold_pct)

    detail = {
        "window": window,
        "window_source": wsource,
        "configured_threshold_pct": threshold_pct,
        "effective_threshold_pct": pct,
        "compression_enabled": bool(enabled),
        "threshold_tokens_cap": None,
    }

    if not enabled:
        # No summary will be written. The session ends when the provider
        # rejects the request, which is the raw window minus whatever output
        # space the request reserves.
        wall = max(1, window - (max_tokens or 0))
        detail["floored_by"] = "compression disabled"
        return wall, "provider", detail

    wall = compaction_threshold(window, pct, max_tokens)

    cap = _dig(cfg, "compression", "threshold_tokens")
    if isinstance(cap, int) and cap > 0:
        detail["threshold_tokens_cap"] = cap
        capped = min(cap, window)
        if capped < wall:
            wall = capped
            detail["floored_by"] = "compression.threshold_tokens"
    return wall, "compact", detail


# ------------------------------------------------------------------ measure
def session_row(con, session_id):
    try:
        return con.execute(
            "SELECT id, title, model, model_config, source, message_count, "
            "tool_call_count, api_call_count, input_tokens, started_at, "
            "last_activity_at, end_reason, parent_session_id, cwd, "
            "system_prompt_hash FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
    except sqlite3.Error:
        return None


def _model_config(row):
    raw = row["model_config"] if row is not None else None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def measure(con, session_id, live_messages=None, profile=None, config=None):
    """Every weight signal for one session. Read-only, never raises.

    ``live_messages`` is the conversation the runtime is about to send, when a
    caller has it (the plugin does, from the ``pre_llm_call`` hook). It is the
    most accurate input available — it is literally the request payload — so it
    is preferred over reconstructing the conversation from the database.
    """
    sig = {
        "session_id": session_id,
        "ok": False,
        "title": None,
        "model": "",
        "provider": "",
        "base_url": "",
        "source": "",
        "live_rows": 0,
        "archived_rows": 0,
        "total_rows": 0,
        "user_rows": 0,
        "tool_calls": 0,
        "api_calls": 0,
        "compactions": 0,
        "has_been_compacted": False,
        "active_hours": 0.0,
        "span_hours": 0.0,
        "tokens": 0,
        "token_source": "none",
        "observed_prompt_tokens": None,
        "overhead_tokens": 0,
        "wall": 0,
        "wall_kind": "compact",
        "wall_detail": {},
        "pct_of_wall": 0.0,
        "started": None,
        "last_activity": None,
        "parent_session_id": None,
        "cwd": "",
    }
    if con is None or not session_id:
        return sig
    row = session_row(con, session_id)
    if row is None:
        return sig

    cfg = config if config is not None else load_config(profile)
    mc = _model_config(row)
    sig["ok"] = True
    sig["title"] = row["title"]
    sig["model"] = row["model"] or mc.get("model") or ""
    sig["provider"] = mc.get("provider") or ""
    sig["base_url"] = mc.get("base_url") or ""
    sig["source"] = row["source"] or ""
    sig["api_calls"] = int(row["api_call_count"] or 0)
    sig["tool_calls"] = int(row["tool_call_count"] or 0)
    sig["started"] = row["started_at"]
    sig["last_activity"] = row["last_activity_at"]
    sig["parent_session_id"] = row["parent_session_id"]
    sig["cwd"] = row["cwd"] or ""

    # --- row census: live vs archived -----------------------------------
    # active = 1 is what the model sees. active = 0, compacted = 1 is history
    # Hermes summarised away but kept on disk. Counting both is the phantom
    # alert described in the module docstring.
    try:
        for r in con.execute(
            "SELECT active, COUNT(*) AS n FROM messages "
            "WHERE session_id = ? GROUP BY active", (session_id,)
        ):
            if r["active"] == 1:
                sig["live_rows"] = int(r["n"])
            else:
                sig["archived_rows"] += int(r["n"])
        sig["total_rows"] = sig["live_rows"] + sig["archived_rows"]
        sig["user_rows"] = int(con.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? "
            "AND active = 1 AND role = 'user'", (session_id,)
        ).fetchone()[0] or 0)
    except sqlite3.Error:
        pass

    # --- compaction history, structurally -------------------------------
    try:
        archived_compacted = int(con.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? AND compacted = 1",
            (session_id,),
        ).fetchone()[0] or 0)
        sig["has_been_compacted"] = archived_compacted > 0
        # Each compaction writes exactly one summary row; earlier summaries are
        # themselves archived by the next pass, so counting summary rows across
        # live AND archived gives the number of compaction events.
        sig["compactions"] = int(con.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? "
            "AND role != 'tool' AND content LIKE ? ESCAPE '\\'",
            (session_id, COMPACTION_PREFIX.replace("_", "\\_") + "%"),
        ).fetchone()[0] or 0)
    except sqlite3.Error:
        pass

    # --- time: active, never span ---------------------------------------
    try:
        stamps = [
            float(r[0]) for r in con.execute(
                "SELECT timestamp FROM messages WHERE session_id = ? "
                "AND timestamp IS NOT NULL ORDER BY timestamp", (session_id,)
            ) if r[0] is not None
        ]
    except sqlite3.Error:
        stamps = []
    if len(stamps) >= 2:
        sig["span_hours"] = max(0.0, (stamps[-1] - stamps[0]) / 3600.0)
        active = 0.0
        for prev, cur in zip(stamps, stamps[1:]):
            gap = cur - prev
            if 0 <= gap < IDLE_GAP_SECONDS:
                active += gap
        sig["active_hours"] = active / 3600.0

    # --- tokens ----------------------------------------------------------
    messages = live_messages
    if not messages:
        messages = _reconstruct(con, session_id)
    est, est_source = estimate_messages(messages)

    # The system prompt is sent on every request but is not part of the message
    # list. It is deduplicated into its own table, so join rather than assume.
    sys_tokens = 0
    if row["system_prompt_hash"]:
        try:
            got = con.execute(
                "SELECT prompt FROM system_prompts WHERE hash = ?",
                (row["system_prompt_hash"],),
            ).fetchone()
            if got and got[0]:
                sys_tokens = _estimate_text(got[0])
        except sqlite3.Error:
            pass

    sig["tokens"] = est + sys_tokens
    sig["token_source"] = "estimate:" + est_source

    wall, kind, detail = resolve_wall(
        sig["model"], sig["base_url"], profile, cfg,
        max_tokens=mc.get("max_tokens") if isinstance(mc.get("max_tokens"), int) else None,
    )
    sig["wall"], sig["wall_kind"], sig["wall_detail"] = wall, kind, detail
    sig["pct_of_wall"] = (sig["tokens"] / wall) if wall else 0.0
    return sig


def _reconstruct(con, session_id):
    """Rebuild the live conversation from the store, shaped for the estimator."""
    out = []
    try:
        rows = con.execute(
            "SELECT role, content, tool_calls, reasoning, reasoning_content "
            "FROM messages WHERE session_id = ? AND active = 1 ORDER BY id",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return out
    for r in rows:
        msg = {"role": r["role"], "content": r["content"] or ""}
        if r["tool_calls"]:
            try:
                parsed = json.loads(r["tool_calls"])
                if isinstance(parsed, list):
                    msg["tool_calls"] = parsed
            except ValueError:
                pass
        if r["reasoning_content"]:
            msg["reasoning_content"] = r["reasoning_content"]
        elif r["reasoning"]:
            msg["reasoning"] = r["reasoning"]
        out.append(msg)
    return out


# ------------------------------------------------- provider-anchored tokens
def apply_observation(sig, previous):
    """Anchor the token estimate on the provider's own prompt_tokens.

    Hermes accumulates ``sessions.input_tokens`` and ``api_call_count``. The
    DIFFERENCE between two samples divided by the calls between them is the
    provider-reported prompt size of the most recent request — exact, not an
    estimate. Measured live: one call's delta was 297,239 tokens while the
    chars/4 estimate of the same live set was 214,715 (0.72x), because tool
    schemas are ~40 tool definitions that live in neither the database nor the
    message list. That 28% gap matters: a gate at 62% of the wall fires late by
    exactly that much.

    So the estimate is corrected by a per-session ``overhead`` (observed minus
    estimated at the same moment), which is dominated by the tool schemas and
    is stable for the life of a session. ``previous`` is this session's last
    sample: ``{"api_calls": int, "input_tokens": int, "overhead": int}``.
    Returns the sample to persist.
    """
    api_now = int(sig.get("api_calls") or 0)
    in_now = int(sig.get("input_tokens_total") or 0)
    sample = {"api_calls": api_now, "input_tokens": in_now,
              "overhead": int((previous or {}).get("overhead") or 0), "at": time.time()}

    prev_api = int((previous or {}).get("api_calls") or 0)
    prev_in = int((previous or {}).get("input_tokens") or 0)
    d_api, d_in = api_now - prev_api, in_now - prev_in
    if prev_api and d_api > 0 and d_in > 0:
        observed = int(d_in / d_api)
        # Sanity fence: a provider that reports nonsense, or a model switch
        # mid-session, must not poison the correction.
        if 0 < observed < 10_000_000:
            sig["observed_prompt_tokens"] = observed
            baseline = sig.get("tokens") or 0
            if baseline:
                sample["overhead"] = max(0, observed - baseline)
            sig["tokens"] = observed
            sig["token_source"] = "provider (usage delta)"
            sig["overhead_tokens"] = sample["overhead"]
            if sig.get("wall"):
                sig["pct_of_wall"] = sig["tokens"] / sig["wall"]
            return sample

    overhead = int(sample.get("overhead") or 0)
    if overhead:
        sig["tokens"] = (sig.get("tokens") or 0) + overhead
        sig["overhead_tokens"] = overhead
        sig["token_source"] = (sig.get("token_source") or "estimate") + "+observed overhead"
        if sig.get("wall"):
            sig["pct_of_wall"] = sig["tokens"] / sig["wall"]
    return sample


# -------------------------------------------------------------------- score
def score(sig):
    """Weight verdict. (tier, reasons, urgency)

    ``tier`` is 0 (stay), 1 (offer a handoff) or 2 (act now, context critical).
    ``reasons`` names every threshold crossed, for a notice the user can check.
    """
    reasons = []
    pct = sig.get("pct_of_wall") or 0.0

    if pct >= CTX_SOFT_PCT:
        reasons.append("context %.0f%% of wall" % (pct * 100))
    if (sig.get("live_rows") or 0) > MSG_THRESHOLD:
        reasons.append("live rows %d > %d" % (sig["live_rows"], MSG_THRESHOLD))
    if (sig.get("tool_calls") or 0) >= TOOLCALL_THRESHOLD:
        reasons.append("tool calls %d" % sig["tool_calls"])
    if (sig.get("active_hours") or 0.0) > HOURS_THRESHOLD:
        reasons.append("active %.1fh" % sig["active_hours"])

    if pct < CTX_GATE_PCT:
        # The gate. Everything above is a proxy; context is the measurement.
        return 0, reasons, "below gate (%.0f%% < %.0f%%)" % (pct * 100, CTX_GATE_PCT * 100)
    if pct >= CTX_CRITICAL_PCT:
        return 2, reasons, "critical"
    if pct >= CTX_HARD_PCT:
        return 2, reasons, "context past %.0f%% of the wall" % (CTX_HARD_PCT * 100)
    if len(reasons) >= SCORE_TO_FIRE:
        return 1, reasons, "%d signals" % len(reasons)
    return 0, reasons, "%d signal(s), need %d" % (len(reasons), SCORE_TO_FIRE)


def bar(pct, width=10):
    filled = max(0, min(width, int(round(pct * width))))
    return "#" * filled + "." * (width - filled)


# ---------------------------------------------------------------------- CLI
def _fmt_ts(value):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(value)))
    except (TypeError, ValueError):
        return "?"


def _load_totals(con, sig):
    row = session_row(con, sig["session_id"])
    if row is not None:
        sig["input_tokens_total"] = int(row["input_tokens"] or 0)
    return sig


def cmd_list(profile):
    con = connect(profile)
    if con is None:
        print("no state.db under %s" % hermes_home(profile))
        return 1
    rows = con.execute(
        "SELECT id, title, message_count, last_activity_at FROM sessions "
        "WHERE archived = 0 ORDER BY COALESCE(last_activity_at, started_at) DESC "
        "LIMIT 15"
    ).fetchall()
    print("%-26s %6s  %-16s %s" % ("session", "rows", "last active", "title"))
    for r in rows:
        title = (r["title"] or "")[:52]
        print("%-26s %6s  %-16s %s" % (
            r["id"], r["message_count"] or 0, _fmt_ts(r["last_activity_at"]), title))
    return 0


def cmd_explain(profile, session_id=None):
    con = connect(profile)
    if con is None:
        print("no state.db under %s" % hermes_home(profile))
        return 1
    cfg = load_config(profile)
    if not session_id:
        got = con.execute(
            "SELECT id FROM sessions WHERE archived = 0 "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1"
        ).fetchone()
        session_id = got[0] if got else None
    if not session_id:
        print("no sessions in the store yet")
        return 1

    sig = measure(con, session_id, profile=profile, config=cfg)
    if not sig["ok"]:
        print("no such session: %s" % session_id)
        return 1
    _load_totals(con, sig)
    detail = sig["wall_detail"]

    print("SESSION  %s" % session_id)
    print("  title            %s" % (sig["title"] or "(untitled)"))
    print("  model            %s" % (sig["model"] or "?"))
    print("  surface          %s" % (sig["source"] or "?"))
    print()
    print("WINDOW")
    print("  context window   %s   (source %s)" % (
        "{:,}".format(detail.get("window", 0)), detail.get("window_source")))
    print("  threshold        %.2f configured -> %.2f effective%s" % (
        detail.get("configured_threshold_pct", 0),
        detail.get("effective_threshold_pct", 0),
        "  (floored: windows under %s compact at %.0f%%)" % (
            "{:,}".format(SMALL_CTX_WINDOW_LIMIT), SMALL_CTX_THRESHOLD_PCT * 100)
        if detail.get("effective_threshold_pct") != detail.get("configured_threshold_pct")
        else ""))
    print("  compression      %s" % ("enabled" if detail.get("compression_enabled") else "DISABLED"))
    if detail.get("threshold_tokens_cap"):
        print("  token cap        %s" % "{:,}".format(detail["threshold_tokens_cap"]))
    print()
    print("WALL -- the token count past which this session stops growing")
    if sig["wall_kind"] == "compact":
        print("  %s tokens, then Hermes COMPACTS IN PLACE:" % "{:,}".format(sig["wall"]))
        print("  the conversation is summarised, and the replaced turns stay on")
        print("  disk (active=0, compacted=1) -- searchable and recoverable.")
    else:
        print("  %s tokens, then THE PROVIDER REFUSES the request" % "{:,}".format(sig["wall"]))
        print("  (compression is disabled, so no summary is written).")
    print()
    print("NOW")
    print("  live rows        %d   (archived on disk: %d)" % (sig["live_rows"], sig["archived_rows"]))
    print("  context          %s / %s  [%s] %.0f%%" % (
        "{:,}".format(sig["tokens"]), "{:,}".format(sig["wall"]),
        bar(sig["pct_of_wall"]), sig["pct_of_wall"] * 100))
    print("  token source     %s" % sig["token_source"])
    if sig["overhead_tokens"]:
        print("                   (+%s measured overhead: tool schemas, not in the db)"
              % "{:,}".format(sig["overhead_tokens"]))
    print("  tool calls       %d      api calls %d" % (sig["tool_calls"], sig["api_calls"]))
    print("  active time      %.1fh   (elapsed span %.1fh, idle included)" % (
        sig["active_hours"], sig["span_hours"]))
    print("  compactions      %d%s" % (
        sig["compactions"],
        "   (%d rows recoverable from disk)" % sig["archived_rows"]
        if sig["has_been_compacted"] else ""))
    print()
    tier, reasons, urgency = score(sig)
    verdict = {0: "STAY HERE", 1: "HANDOFF DUE", 2: "HANDOFF NOW"}[tier]
    print("VERDICT  %s  (%s)" % (verdict, urgency))
    for reason in reasons:
        print("  - %s" % reason)
    if tier == 0 and reasons:
        print("  gate: no handoff below %.0f%% of the wall, whatever else tripped."
              % (CTX_GATE_PCT * 100))
    return 0


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass  # Python 3.6 or a stream that cannot be reconfigured

    profile = None
    session_id = None
    as_json = False
    want_list = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        if arg == "--json":
            as_json = True
        elif arg == "--list":
            want_list = True
        elif arg == "--explain":
            pass  # default action
        elif arg in ("--profile", "-p") and i + 1 < len(argv):
            i += 1
            profile = argv[i]
        elif arg in ("--session-id", "-s") and i + 1 < len(argv):
            i += 1
            session_id = argv[i]
        elif not arg.startswith("-") and session_id is None:
            session_id = arg
        i += 1

    if want_list:
        return cmd_list(profile)
    if not as_json:
        return cmd_explain(profile, session_id)

    con = connect(profile)
    if con is None:
        print(json.dumps({"error": "no state.db", "home": str(hermes_home(profile))}))
        return 1
    if not session_id:
        got = con.execute(
            "SELECT id FROM sessions WHERE archived = 0 "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1"
        ).fetchone()
        session_id = got[0] if got else ""
    sig = measure(con, session_id, profile=profile)
    _load_totals(con, sig)
    tier, reasons, urgency = score(sig)
    sig["tier"], sig["reasons"], sig["urgency"] = tier, reasons, urgency
    print(json.dumps(sig, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
