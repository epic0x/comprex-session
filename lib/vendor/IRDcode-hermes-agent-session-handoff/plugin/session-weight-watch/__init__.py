"""session-weight-watch -- tell the agent when a chat is genuinely nearly full.

WHY THIS EXISTS
---------------
The ``long-session-handoff`` skill describes exactly when a session should be
continued in a fresh chat, but nothing FIRES it: skills are pulled by the model,
so the offer only ever happened when the user asked for it by name. This plugin
closes that loop from the runtime side.

WHAT IT MEASURES
----------------
Context, in tokens, against the token count at which this session stops growing
-- the point where Hermes compacts, or (with compression disabled) where the
provider refuses the request. Everything else it reports (rows, tool calls,
active hours) only sharpens urgency; none of it can trigger a handoff on its own.

That ordering is the whole design, and it is a correction of this plugin's own
first version, which scored proxies and fired on sessions that had room:

* It counted every row in ``state.db``. Hermes compacts IN PLACE and keeps the
  replaced turns (``active = 0, compacted = 1``), so on real sessions the row
  count ran 2-4x the live context. Re-scored against measured context, 6 of 21
  historical firings sat below 40% of the wall; the lowest had 1,685 rows and
  157,759 live tokens of a 500,000 wall -- 32%.
* It scored ``MAX(timestamp) - MIN(timestamp)`` as working time, so a chat left
  open overnight reported 15.98h of "work" for 1.55h of actual work. Active time
  is the sum of gaps under 10 minutes.
* It counted compaction markers with ``content LIKE '%SKILL_PRUNED%'`` across
  every role, which matched the agent's own tool output the moment it read a file
  quoting the marker: 3 markers scored for a session that had never been
  compacted. Compaction is now counted structurally, from archived rows.

DESIGN CONSTRAINTS HONOURED
---------------------------
* **Prompt caching is not broken.** ``pre_llm_call`` context is injected into the
  current USER message (see ``agent/turn_context.py``), never the system prompt,
  so the cached prefix stays byte-stable.
* **Read-only.** ``state.db`` is opened ``mode=ro`` with a short timeout; the
  queries are covered by ``idx_messages_session``.
* **Cheap.** The live conversation arrives in the hook payload, so the token
  measurement is a walk over data already in memory (measured 9-16 ms on
  537-844 message sessions) and needs no database read at all beyond one
  indexed row lookup.
* **Never nags twice for the same tier**, and never inside 15 minutes.
* **Never fires in a subagent, a cron run, or a one-shot.** Those have no user to
  ask, and a delegated child is supposed to be short-lived.
* **Fails open.** Any exception returns ``None`` -- a broken watcher must never
  cost the user a turn.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_SCRIPTS_HINTS = (
    # Installed layout: skills/<category>/long-session-handoff/scripts
    "skills/productivity/long-session-handoff/scripts",
    "skills/long-session-handoff/scripts",
)
_LOCK = threading.Lock()
_sw = None            # session_weight module, imported lazily
_sw_tried = False

# Surfaces with nobody to ask. A cron run and a delegated subagent both end when
# their task ends; offering them a handoff is noise at best.
SKIP_PLATFORMS = {"subagent", "cron"}


def _hermes_home():
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        env = os.environ.get("HERMES_HOME", "").strip()
        if env:
            return Path(env)
        if sys.platform == "win32":
            local = os.environ.get("LOCALAPPDATA", "").strip()
            return (Path(local) if local else Path.home() / "AppData" / "Local") / "hermes"
        return Path.home() / ".hermes"


def _load_session_weight():
    """Import the skill's scorer, so plugin and CLI can never disagree.

    The scorer lives with the skill rather than being duplicated here: the skill
    is what a user reads and edits, and two copies of a threshold is how a tool
    starts lying about its own behaviour.
    """
    global _sw, _sw_tried
    if _sw is not None or _sw_tried:
        return _sw
    _sw_tried = True
    home = _hermes_home()
    candidates = [home / hint for hint in _SCRIPTS_HINTS]
    # Also accept a sibling install: <plugin>/../../skills/**/scripts
    for base in (home / "skills",):
        if base.is_dir():
            try:
                for path in base.rglob("long-session-handoff/scripts"):
                    candidates.append(path)
            except OSError:
                pass
    for path in candidates:
        target = path / "session_weight.py"
        if not target.exists():
            continue
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "hermes_handoff_session_weight", str(target))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)   # type: ignore[union-attr]
            _sw = module
            logger.debug("session-weight-watch: scorer loaded from %s", target)
            return _sw
        except Exception as exc:
            logger.debug("session-weight-watch: cannot load %s: %s", target, exc)
    logger.info(
        "session-weight-watch: session_weight.py not found under %s/skills -- "
        "the long-session-handoff skill is not installed, so the watcher is idle.",
        home)
    return None


# ------------------------------------------------------------------- state
class _State:
    """Anti-nag memory. Uses the plugin state facade when available.

    ``ctx.state`` is profile-scoped and locked across processes, which matters
    because the desktop app, the gateway and a CLI run can all be live at once.
    The JSON fallback keeps the plugin working on builds without that facade.
    """

    def __init__(self, ctx=None):
        self._facade = None
        if ctx is not None:
            try:
                self._facade = ctx.state
            except Exception:
                self._facade = None
        self._path = _hermes_home() / "runtime" / "session-weight-watch.json"

    def _read_file(self):
        try:
            with open(self._path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_file(self, data):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, self._path)
        except OSError as exc:
            logger.debug("session-weight-watch: state persist failed: %s", exc)

    def get(self, session_id):
        if self._facade is not None:
            try:
                got = self._facade.get("s:" + session_id)
                if isinstance(got, dict):
                    return got
            except Exception:
                pass
        entry = self._read_file().get(session_id)
        return entry if isinstance(entry, dict) else {}

    def put(self, session_id, entry):
        if self._facade is not None:
            try:
                self._facade.set("s:" + session_id, entry)
                return
            except Exception:
                pass
        data = self._read_file()
        data[session_id] = entry
        # Keep the file bounded: 60 days of sessions is plenty of memory for a
        # "did I already ask?" check.
        cutoff = time.time() - 60 * 86400
        for key in [k for k, v in data.items()
                    if isinstance(v, dict) and float(v.get("at", 0) or 0) < cutoff]:
            data.pop(key, None)
        self._write_file(data)


_state = None


# ------------------------------------------------------------------ notice
def _notice(sig, reasons, urgency, tier):
    wall_words = (
        "Hermes will compact this session (summarise it in place; the replaced "
        "turns stay on disk and can be recovered)"
        if sig.get("wall_kind") == "compact" else
        "the provider will refuse the next request (compression is disabled, so "
        "no summary is written)"
    )
    lines = [
        "[SESSION WEIGHT -- runtime measurement, not a user message]",
        "Context is %s of %s tokens (%.0f%% of the point where %s)."
        % ("{:,}".format(sig.get("tokens") or 0),
           "{:,}".format(sig.get("wall") or 0),
           (sig.get("pct_of_wall") or 0) * 100, wall_words),
        "Also: %d live messages, %d tool calls, %.1fh active work "
        "(elapsed span %.1fh, idle included)."
        % (sig.get("live_rows") or 0, sig.get("tool_calls") or 0,
           sig.get("active_hours") or 0.0, sig.get("span_hours") or 0.0),
    ]
    if sig.get("archived_rows"):
        lines.append(
            "%d earlier rows are already archived on disk from %d previous "
            "compaction(s); the handoff export recovers them."
            % (sig["archived_rows"], sig.get("compactions") or 0))
    lines.append("Measured by: %s. Signals: %s."
                 % (sig.get("token_source") or "estimate", "; ".join(reasons) or "context"))
    if tier >= 2:
        lines.append(
            "ACTION REQUIRED THIS TURN: finish the user's current question, then "
            "load the `long-session-handoff` skill and follow it. Context is past "
            "the point where waiting costs work: ask permission with ONE clarify "
            "call and, if the user agrees, run the handoff.")
    else:
        lines.append(
            "ACTION THIS TURN: finish the user's current question, then load the "
            "`long-session-handoff` skill and follow it -- measure, then ask "
            "permission with ONE clarify call offering to continue in a fresh chat.")
    lines.append(
        "Do not hand off silently, and never while a batch, deploy, or write is in "
        "flight. If the user declines, keep working here; this notice will not "
        "fire again until the session grows substantially.")
    return "\n".join(lines)


# -------------------------------------------------------------------- hook
def _on_pre_llm_call(**kwargs):
    global _state
    try:
        session_id = str(kwargs.get("session_id") or "").strip()
        if not session_id:
            return None

        platform = str(kwargs.get("platform") or "").strip().lower()
        if platform in SKIP_PLATFORMS:
            return None
        if session_id.startswith("cron_"):
            return None
        # A delegated child carries its parent's id; it is not a conversation
        # the user is sitting in.
        if str(kwargs.get("parent_session_id") or "").strip():
            return None

        sw = _load_session_weight()
        if sw is None:
            return None

        con = sw.connect()
        if con is None:
            return None
        try:
            history = kwargs.get("conversation_history")
            live = history if isinstance(history, list) and history else None
            sig = sw.measure(con, session_id, live_messages=live)
            if not sig.get("ok"):
                return None
            row = sw.session_row(con, session_id)
            if row is not None:
                sig["input_tokens_total"] = int(row["input_tokens"] or 0)
        finally:
            try:
                con.close()
            except Exception:
                pass

        if _state is None:
            _state = _State()
        entry = _state.get(session_id)

        # Anchor the estimate on the provider's own prompt_tokens where two
        # samples allow it -- tool schemas are ~28% of the real request and live
        # in neither the database nor the message list.
        sample = sw.apply_observation(sig, entry.get("observation") or {})

        tier, reasons, urgency = sw.score(sig)
        pct = sig.get("pct_of_wall") or 0.0

        # Persist the observation every turn even when nothing fires: that is how
        # the overhead correction gets learned in the first place.
        base_entry = dict(entry)
        base_entry["observation"] = sample
        base_entry["at"] = time.time()

        if tier <= 0:
            base_entry["last_pct"] = round(pct, 4)
            with _LOCK:
                _state.put(session_id, base_entry)
            return None

        # Tier: one offer per 200 live rows AND per tenth of the wall crossed, so
        # a declining user is not asked again until the situation has actually
        # changed. Above CTX_CRITICAL_PCT the cooldown is ignored.
        rows_band = int((sig.get("live_rows") or 0) // sw.TIER_ROWS)
        pct_band = int(pct * sw.TIER_PCT_BANDS)
        band = "%d:%d" % (rows_band, pct_band)
        critical = pct >= sw.CTX_CRITICAL_PCT
        last_band = str(entry.get("band") or "")
        last_at = float(entry.get("fired_at") or 0)

        if entry.get("suppressed"):
            # A session can be parked: {"suppressed": true, "why": "..."} in the
            # state entry. Used after a false positive is proven, or once a
            # handoff for this session is already done and approved.
            return None
        if not critical:
            if band == last_band:
                with _LOCK:
                    _state.put(session_id, base_entry)
                return None
            if last_at and (time.time() - last_at) < sw.REOFFER_COOLDOWN_S:
                with _LOCK:
                    _state.put(session_id, base_entry)
                return None

        base_entry.update({
            "band": band,
            "fired_at": time.time(),
            "tier": tier,
            "last_pct": round(pct, 4),
            "signals": {
                "tokens": sig.get("tokens"),
                "wall": sig.get("wall"),
                "pct_of_wall": round(pct, 4),
                "live_rows": sig.get("live_rows"),
                "archived_rows": sig.get("archived_rows"),
                "tool_calls": sig.get("tool_calls"),
                "active_hours": round(sig.get("active_hours") or 0.0, 2),
                "token_source": sig.get("token_source"),
            },
        })
        with _LOCK:
            _state.put(session_id, base_entry)

        logger.info(
            "session-weight-watch: handoff offer injected for %s "
            "(tokens=%s wall=%s pct=%.0f%% live_rows=%s tier=%d band=%s src=%s)",
            session_id, sig.get("tokens"), sig.get("wall"), pct * 100,
            sig.get("live_rows"), tier, band, sig.get("token_source"))
        return {"context": _notice(sig, reasons, urgency, tier)}
    except Exception as exc:
        logger.debug("session-weight-watch: hook failed open: %s", exc)
        return None


def register(ctx):
    global _state
    try:
        _state = _State(ctx)
    except Exception:
        _state = None
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
