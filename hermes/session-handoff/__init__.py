"""session-handoff (comprex session): open a fresh session instead of compressing a long one.

Why
---
Compression rewrites a long chat into a model-written summary. The summary costs a model call,
can drop details, and the original turns are no longer in the live context. This plugin keeps the
old session untouched and starts a new one that points at it. Exact details stay one lookup away.

How it works
------------
* ``pre_gateway_dispatch`` (gateway process, before the turn starts): when the routed session for
  an inbound message has ``last_prompt_tokens`` at or above ``threshold_tokens`` (the size of the
  PREVIOUS turn's prompt, persisted in the routing index, so this survives restarts), and no turn
  is running for that key, the session is retired through the core ``SessionStore.reset_session``
  (the same path ``/new`` uses: old row ended ``session_reset``, new row has
  ``parent_session_id`` = old id). The cached agent is evicted softly. Nothing is sent to the chat.
  The retirement happens between turns, never mid-turn.
* A deterministic note is built from the old session's rows in state.db (no model call): old id,
  thread title, last user ask, last assistant reply excerpt, work item ids and PR/issue links seen
  in the last messages, and the sub-agents this chat started that have not reported back. It is
  stored in a small ledger file keyed by the NEW session id.
* ``pre_llm_call``: on the new session's first turn the note is returned as plugin context, which
  the core injects into the user message. One-shot.

The fresh session is called the "Handoff agent". It is the main session for that chat, not a
sub-agent. "Sub-agent" means only a ``delegate_task`` child.

Skips: cron / CLI / non-thread Discord chats, internal events, slash commands, a running turn,
a live async delegation owned by the old session (its completion would be dropped by the
``session_reset`` boundary, so the handoff waits until it lands), and more than
``max_consecutive_handoffs`` handoffs in a row without a turn below the threshold.

Config (``plugins.entries.session-handoff.settings``):
  enabled                   bool, default true
  threshold_tokens          int,  default 120000
  platforms                 list, default [discord, telegram]
  discord_threads_only      bool, default true
  scan_messages             int,  default 60  (rows read from the old session for the note)
  max_consecutive_handoffs  int,  default 3   (0 = no cap)
  work_item_patterns        list of regexes, default [] (ids to list in the note, for example
                            "[A-Z][A-Z0-9]+-\\d+" for Jira-style keys)
Force file: ``$HERMES_HOME/session-handoff/force.json`` -> {"session_keys": [...]} hands off the
named routing keys on their next inbound message regardless of the threshold (for testing).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("hermes_plugins.session_handoff")

PLUGIN_ID = "session-handoff"
DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "threshold_tokens": 120_000,
    "platforms": ["discord", "telegram"],
    "discord_threads_only": True,
    "scan_messages": 60,
    "max_consecutive_handoffs": 3,
    "work_item_patterns": [],
}
_CTX: Any = None
_KEY_LOCKS: Dict[str, asyncio.Lock] = {}
_SYNC_KEY_LOCKS: Dict[str, threading.Lock] = {}
_SYNC_LOCKS_GUARD = threading.Lock()

# ----------------------------------------------------------------------------------------------
# Config / paths
# ----------------------------------------------------------------------------------------------


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def data_dir() -> Path:
    d = _hermes_home() / "session-handoff"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_settings() -> Dict[str, Any]:
    out = dict(DEFAULTS)
    if _CTX is not None:
        for k in DEFAULTS:
            with contextlib.suppress(Exception):
                v = _CTX.get_config(k, None)
                if v is not None:
                    out[k] = v
    try:
        out["threshold_tokens"] = int(out["threshold_tokens"])
    except (TypeError, ValueError):
        out["threshold_tokens"] = DEFAULTS["threshold_tokens"]
    try:
        out["max_consecutive_handoffs"] = max(0, int(out["max_consecutive_handoffs"]))
    except (TypeError, ValueError):
        out["max_consecutive_handoffs"] = DEFAULTS["max_consecutive_handoffs"]
    if isinstance(out.get("platforms"), str):
        out["platforms"] = [p.strip() for p in out["platforms"].split(",") if p.strip()]
    if isinstance(out.get("work_item_patterns"), str):
        out["work_item_patterns"] = [out["work_item_patterns"]]
    return out


# ----------------------------------------------------------------------------------------------
# Ledger (survives restarts): pending notes keyed by NEW session id + an audit list
# ----------------------------------------------------------------------------------------------


def _ledger_path() -> Path:
    return data_dir() / "ledger.json"


@contextlib.contextmanager
def _locked():
    import fcntl
    lock = open(data_dir() / ".ledger.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(Exception):
            fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _read_ledger() -> Dict[str, Any]:
    try:
        with open(_ledger_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("pending", {})
            data.setdefault("handoffs", [])
            return data
    except FileNotFoundError:
        pass
    except Exception:
        logger.warning("session-handoff: ledger unreadable; starting a new one", exc_info=True)
    return {"pending": {}, "handoffs": []}


def _write_ledger(data: Dict[str, Any]) -> None:
    tmp = _ledger_path().with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, _ledger_path())


def record_handoff(*, new_session_id: str, old_session_id: str, session_key: str, note: str,
                   last_prompt_tokens: int, reason: str) -> None:
    with _locked():
        data = _read_ledger()
        cutoff = time.time() - 30 * 86400  # undelivered notes for sessions that never got a turn
        data["pending"] = {k: v for k, v in data["pending"].items() if (v.get("created_at") or 0) > cutoff}
        data["pending"][new_session_id] = {"old_session_id": old_session_id, "note": note,
                                           "created_at": time.time()}
        chains = data.setdefault("chains", {})
        chains[session_key] = int(chains.get(session_key) or 0) + 1
        data["handoffs"] = data["handoffs"][-5000:]  # audit log only
        data["handoffs"].append({
            "at": time.time(), "session_key": session_key, "old_session_id": old_session_id,
            "new_session_id": new_session_id, "last_prompt_tokens": int(last_prompt_tokens or 0),
            "reason": reason, "note_chars": len(note), "delivered_at": None,
        })
        _write_ledger(data)


def consecutive_handoffs(session_key: str) -> int:
    """Handoffs in a row for this key since its last turn below the threshold."""
    with _locked():
        return int((_read_ledger().get("chains") or {}).get(session_key) or 0)


def reset_chain(session_key: str) -> None:
    """A turn finished below the threshold: the chain of handoffs in a row is over."""
    with _locked():
        data = _read_ledger()
        if (data.get("chains") or {}).get(session_key):
            data["chains"].pop(session_key, None)
            _write_ledger(data)


def pop_pending_note(session_id: str, session_key: Optional[str] = None) -> Optional[str]:
    if not session_id:
        return None
    with _locked():
        data = _read_ledger()
        item = data["pending"].pop(session_id, None)
        if item is None and session_key:
            by_key = data.setdefault("pending_by_key", {})
            cand = by_key.get(session_key)
            if cand and cand.get("old_session_id") != session_id:
                item = by_key.pop(session_key)
                data["handoffs"].append({
                    "at": time.time(), "session_key": session_key, "old_session_id": item.get("old_session_id"),
                    "new_session_id": session_id, "last_prompt_tokens": item.get("last_prompt_tokens", 0),
                    "reason": "row_already_ended_after_restart", "note_chars": len(item.get("note") or ""),
                    "delivered_at": None})
        if item is None:
            return None
        for h in reversed(data["handoffs"]):
            if h.get("new_session_id") == session_id and not h.get("delivered_at"):
                h["delivered_at"] = time.time()
                break
        _write_ledger(data)
    return item.get("note")


def _forced_keys() -> set:
    try:
        with open(data_dir() / "force.json", encoding="utf-8") as fh:
            return set((json.load(fh) or {}).get("session_keys") or [])
    except Exception:
        return set()


def _clear_forced_key(key: str) -> None:
    path = data_dir() / "force.json"
    with _locked():
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh) or {}
        except Exception:
            return
        keys = [k for k in (data.get("session_keys") or []) if k != key]
        data["session_keys"] = keys
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)


# ----------------------------------------------------------------------------------------------
# Pure decision logic (unit-tested)
# ----------------------------------------------------------------------------------------------


def _platform_of(source: Any) -> str:
    p = getattr(source, "platform", None)
    return str(getattr(p, "value", p) or "").lower()


def eligible_source(source: Any, settings: Dict[str, Any]) -> bool:
    """Discord threads and Telegram chats only (cron/oneshot/CLI never reach the gateway hook)."""
    platform = _platform_of(source)
    allowed = [str(p).lower() for p in (settings.get("platforms") or [])]
    if platform not in allowed:
        return False
    if platform == "discord" and settings.get("discord_threads_only", True):
        return getattr(source, "chat_type", None) == "thread" or bool(getattr(source, "thread_id", None))
    return True


def should_handoff(*, last_prompt_tokens: Optional[int], settings: Dict[str, Any], running: bool,
                   live_delegation: bool, forced: bool = False, consecutive: int = 0) -> tuple[bool, str]:
    """(decision, reason). Never while a turn runs or an async delegation still owns the session.

    ``consecutive`` is the number of handoffs in a row for this chat without a turn below the
    threshold. It stops a loop when even a fresh session starts above the threshold (for example
    a threshold set below the size of the system prompt). A forced handoff ignores the cap."""
    if not settings.get("enabled", True):
        return False, "disabled"
    if running:
        return False, "turn_running"
    if live_delegation:
        return False, "live_delegation"
    if forced:
        return True, "forced"
    tokens = int(last_prompt_tokens or 0)
    if tokens < int(settings.get("threshold_tokens") or DEFAULTS["threshold_tokens"]):
        return False, "below_threshold"
    cap = int(settings.get("max_consecutive_handoffs", DEFAULTS["max_consecutive_handoffs"]) or 0)
    if cap and int(consecutive or 0) >= cap:
        return False, "max_consecutive_handoffs"
    return True, f"threshold:{tokens}"


# ----------------------------------------------------------------------------------------------
# Deterministic note builder (unit-tested; read-only SQL, no LLM)
# ----------------------------------------------------------------------------------------------

_PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/\d+")
_SHORT_REF = re.compile(r"(?<![\w/])[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+\b")


def compile_work_item_patterns(patterns: Optional[Iterable[str]]) -> List["re.Pattern[str]"]:
    """User-supplied id patterns (``work_item_patterns``). Invalid regexes are skipped."""
    out = []
    for p in patterns or []:
        try:
            out.append(re.compile(str(p)))
        except re.error:
            logger.warning("session-handoff: ignoring invalid work_item_patterns entry %r", p)
    return out


def _find_all(pattern: "re.Pattern[str]", text: str) -> List[str]:
    return [m.group(0) for m in pattern.finditer(text)]
_REPLY_PREFIX = re.compile(r"^\[Replying to: .*?\]\s*\n+", re.S)


def _text_of(content: Any) -> str:
    if content is None:
        return ""
    text = str(content)
    if text[:1] == "[" and text.rstrip()[-1:] == "]":
        with contextlib.suppress(Exception):
            parts = json.loads(text)
            if isinstance(parts, list):
                text = "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
    return text.strip()


def _excerpt(text: str, limit: int, *, tail: bool = False) -> str:
    text = re.sub(r"\s+\n", "\n", text).strip()
    if len(text) <= limit:
        return text
    return ("…" + text[-limit:]) if tail else (text[:limit] + "…")


def _uniq(items: Iterable[str], limit: int) -> List[str]:
    seen, out = set(), []
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
        if len(out) >= limit:
            break
    return out


def read_recent_rows(db_path: str, session_id: str, scan: int) -> List[Dict[str, Any]]:
    """Newest-first user/assistant rows of one session (read-only connection)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        cur = conn.execute(
            "SELECT id, role, content, timestamp FROM messages WHERE session_id = ? "
            "AND role IN ('user','assistant') ORDER BY id DESC LIMIT ?", (session_id, int(scan)))
        return [{"id": r[0], "role": r[1], "content": r[2], "timestamp": r[3]} for r in cur.fetchall()]
    finally:
        conn.close()


def session_meta(db_path: str, session_id: str) -> Dict[str, Any]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        r = conn.execute("SELECT title, display_name, message_count, parent_session_id FROM sessions WHERE id = ?",
                         (session_id,)).fetchone()
        return {} if r is None else {"title": r[0], "display_name": r[1], "message_count": r[2],
                                     "parent_session_id": r[3]}
    finally:
        conn.close()


def sub_agents_for_key(session_key: str, db_path: Optional[str] = None, limit: int = 8) -> List[Dict[str, Any]]:
    """Async delegations dispatched from this chat whose result has not landed yet (newest first).

    The Handoff agent must know about them: without this, a fresh session can start the same job a
    second time in the same working directory."""
    if not session_key:
        return []
    db_path = db_path or str(_hermes_home() / "state.db")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT delegation_id, state, delivery_state, dispatched_at, task_json FROM async_delegations "
            "WHERE origin_session = ? AND (state = 'running' OR delivery_state != 'delivered') "
            "ORDER BY dispatched_at DESC LIMIT ?", (session_key, int(limit))).fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()
    for did, state, delivery, dispatched, task_json in rows:
        goals: List[str] = []
        with contextlib.suppress(Exception):
            tj = json.loads(task_json or "{}")
            goals = [str(g) for g in (tj.get("goals") or [])] or [
                str(t.get("goal", "")) for t in (tj.get("tasks") or []) if isinstance(t, dict)]
        out.append({"id": did, "state": state, "delivery": delivery, "dispatched_at": dispatched,
                    "goals": [g for g in goals if g]})
    return out


def build_note(*, old_session_id: str, thread_title: str, rows: List[Dict[str, Any]],
               last_prompt_tokens: int = 0, message_count: Optional[int] = None,
               sub_agents: Optional[List[Dict[str, Any]]] = None,
               work_item_patterns: Optional[Iterable[str]] = None) -> str:
    """Short deterministic continuity note. ``rows`` newest first.

    Naming: the new session is the "Handoff agent" (a "comprex session"), never a "sub-agent".
    Sub-agents are the delegate_task children this chat dispatched; they are listed so the Handoff
    agent waits for them instead of redoing their work."""
    last_user = next((r for r in rows if r["role"] == "user" and _text_of(r["content"])), None)
    last_asst = next((r for r in rows if r["role"] == "assistant" and _text_of(r["content"])), None)
    blob = "\n".join(_text_of(r["content"]) for r in rows)
    links = _uniq(_PR_URL.findall(blob), 12)
    items = _uniq([m for pat in compile_work_item_patterns(work_item_patterns) for m in _find_all(pat, blob)], 10)
    short = _uniq([s for s in _SHORT_REF.findall(blob) if s not in items], 10)
    lines = [
        f"[System note: Session handoff (comprex session). You are the Handoff agent for this chat, "
        f"not a sub-agent: the main session for this chat, opened fresh; it continues session "
        f"{old_session_id} (thread \"{thread_title or 'untitled'}\"), which was retired instead of "
        f"compressed"
        + (f" at ~{int(last_prompt_tokens):,} prompt tokens" if last_prompt_tokens else "")
        + (f", {message_count} messages" if message_count else "") + ".",
        f"The full, exact history is still in that session. When the user refers to earlier work, "
        f"or you need a detail (ids, commands, decisions, numbers), fetch it with the session "
        f"history tool (session_search) using session_id=\"{old_session_id}\" "
        f"(or read state.db messages for that session_id). Do not guess or reconstruct from memory.",
    ]
    if last_user:
        ask = _REPLY_PREFIX.sub("", _text_of(last_user["content"]))
        lines.append(f"Last user message in the old session (msg {last_user['id']}): "
                     f"{_excerpt(ask, 500, tail=True)}")
    if last_asst:
        lines.append(f"Last assistant reply in the old session (msg {last_asst['id']}): "
                     f"{_excerpt(_text_of(last_asst['content']), 600)}")
    if sub_agents:
        lines.append("Sub-agents this chat dispatched that have not reported back yet. They are still "
                     "doing their jobs: do NOT start the same work yourself; wait for their result, "
                     "read their transcript under $HERMES_HOME/cache/delegation/live/<id>/, or steer/stop "
                     "them first:")
        for d in sub_agents[:8]:
            goal = _excerpt(" | ".join(d.get("goals") or []) or "(goal not recorded)", 220)
            lines.append(f"- {d.get('id')} ({d.get('state')}, delivery {d.get('delivery')}): {goal}")
    if items:
        lines.append("Work item ids seen recently: " + ", ".join(items))
    if links:
        lines.append("PR/issue links seen recently: " + ", ".join(links))
    if short:
        lines.append("Other refs seen recently: " + ", ".join(short))
    lines.append("Do not announce this note unless asked; just continue the work.]")
    return "\n".join(lines)


# ----------------------------------------------------------------------------------------------
# Gateway side
# ----------------------------------------------------------------------------------------------


def _db_for(store: Any, key: str) -> Any:
    """The SessionDB serving ``key``: ``_db_for_key`` on multi-profile cores, ``_db`` on older ones."""
    finder = getattr(store, "_db_for_key", None)
    if callable(finder):
        with contextlib.suppress(Exception):
            return finder(key)
        return None
    return getattr(store, "_db", None)


def _db_path_for(store: Any, key: str) -> str:
    with contextlib.suppress(Exception):
        db = _db_for(store, key)
        if db is not None and getattr(db, "db_path", None):
            return str(db.db_path)
    return str(_hermes_home() / "state.db")


def _live_delegation(session_key: str, session_id: str) -> bool:
    try:
        from tools.async_delegation import has_live_for_session
        return bool(has_live_for_session(session_key=session_key, parent_session_id=session_id))
    except Exception:
        return False


# Rows ended by these reasons are reopened/healed by core routing; never treat them as a handoff.
_CORE_HEALED_END_REASONS = {"agent_close", "ws_orphan_reap", "superseded_by_resume", "startup_orphan_reap",
                            "compression"}


def _ended_by_boundary(store: Any, key: str, session_id: str) -> bool:
    """The routed row was ended out-of-band (e.g. an operator's end_session(..., 'session_reset')).
    Core would open a fresh session WITHOUT any pointer; hand it off so the note is delivered."""
    try:
        db = _db_for(store, key)
        row = db.get_session(session_id) if db is not None else None
    except Exception:
        return False
    reason = (row or {}).get("end_reason")
    return bool(reason) and reason not in _CORE_HEALED_END_REASONS


def latest_row_for_key(db_path: str, session_key: str) -> Optional[Dict[str, Any]]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        r = conn.execute("SELECT id, end_reason, message_count, title, display_name FROM sessions "
                         "WHERE session_key = ? ORDER BY started_at DESC LIMIT 1", (session_key,)).fetchone()
        return None if r is None else {"id": r[0], "end_reason": r[1], "message_count": r[2],
                                       "title": r[3], "display_name": r[4]}
    finally:
        conn.close()


def session_key_of(db_path: str, session_id: str) -> Optional[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        r = conn.execute("SELECT session_key FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return r[0] if r else None
    finally:
        conn.close()


async def _stage_note_for_unrouted_key(store: Any, source: Any, key: str, settings: Dict[str, Any]) -> None:
    await asyncio.to_thread(_stage_note_for_unrouted_key_sync, store, source, key, settings)


def _stage_note_for_unrouted_key_sync(store: Any, source: Any, key: str, settings: Dict[str, Any]) -> None:
    """After a restart core prunes routes whose row was ended out-of-band; the next message then
    opens a parentless session. Stage a note by routing key so that first turn still gets a pointer.
    A user /new always leaves a NEWER successor row, so it never matches here."""
    db_path = _db_path_for(store, key)
    row = latest_row_for_key(db_path, key)
    if not row or not row.get("end_reason") or row["end_reason"] in _CORE_HEALED_END_REASONS:
        return
    if row["end_reason"] in ("compression",) or not row.get("message_count"):
        return
    with _locked():
        if _read_ledger().get("pending_by_key", {}).get(key, {}).get("old_session_id") == row["id"]:
            return
    rows = read_recent_rows(db_path, row["id"], int(settings.get("scan_messages") or 60))
    title = getattr(source, "chat_name", None) or row.get("title") or row.get("display_name") or ""
    note = build_note(old_session_id=row["id"], thread_title=str(title), rows=rows,
                      message_count=row.get("message_count"), sub_agents=sub_agents_for_key(key),
                      work_item_patterns=settings.get("work_item_patterns"))
    with _locked():
        data = _read_ledger()
        data.setdefault("pending_by_key", {})[key] = {"old_session_id": row["id"], "note": note,
                                                      "created_at": time.time(), "last_prompt_tokens": 0}
        _write_ledger(data)
    logger.info("session-handoff: staged note for %s (previous %s ended %s)", key, row["id"], row["end_reason"])


def _note_for_entry(store: Any, source: Any, session_key: str, entry: Any) -> str:
    """Build the continuity note for the routed ``entry`` (read-only state.db access)."""
    old_sid = entry.session_id
    tokens = int(getattr(entry, "last_prompt_tokens", 0) or 0)
    db_path = _db_path_for(store, session_key)
    settings = load_settings()
    try:
        rows = read_recent_rows(db_path, old_sid, int(settings.get("scan_messages") or 60))
        meta = session_meta(db_path, old_sid)
    except Exception:
        logger.warning("session-handoff: could not read old session %s; note will be minimal", old_sid, exc_info=True)
        rows, meta = [], {}
    title = (getattr(source, "chat_name", None) or getattr(entry, "display_name", None)
             or meta.get("title") or meta.get("display_name") or "")
    return build_note(old_session_id=old_sid, thread_title=str(title), rows=rows,
                      last_prompt_tokens=tokens, message_count=meta.get("message_count"),
                      sub_agents=sub_agents_for_key(session_key),
                      work_item_patterns=settings.get("work_item_patterns"))


def _authorized(gateway: Any, source: Any) -> bool:
    """Same sender check core runs after this hook. Older cores only have ``_is_user_authorized``."""
    for name in ("_is_user_authorized_for_source", "_is_user_authorized"):
        fn = getattr(gateway, name, None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return bool(fn(source))
            return True
    return True


async def perform_handoff(gateway: Any, source: Any, session_key: str, entry: Any, reason: str) -> Optional[Any]:
    """Retire ``entry`` and route ``session_key`` to a fresh session. Returns the new entry."""
    store = gateway.session_store
    old_sid = entry.session_id
    tokens = int(getattr(entry, "last_prompt_tokens", 0) or 0)
    note = await asyncio.to_thread(_note_for_entry, store, source, session_key, entry)
    model_override = getattr(entry, "model_override", None)

    # Re-check after the awaits above: an internal event may have started a turn meanwhile.
    with contextlib.suppress(Exception):
        if gateway._is_session_running(session_key):
            logger.info("session-handoff: %s became busy; deferring", session_key)
            return None
    current = store.lookup_by_session_key(session_key)
    if current is None or current.session_id != old_sid:
        return None  # route moved (/new, /resume) while we read; nothing to do
    new_entry = await gateway.async_session_store.reset_session(session_key)
    if new_entry is None:
        return None
    with contextlib.suppress(Exception):
        gateway._evict_cached_agent(session_key)
    if model_override:
        with contextlib.suppress(Exception):
            await gateway.async_session_store.set_model_override(session_key, model_override)
    with contextlib.suppress(Exception):
        await asyncio.to_thread(gateway._sync_telegram_topic_binding, source, new_entry, reason="session-handoff")
    record_handoff(new_session_id=new_entry.session_id, old_session_id=old_sid, session_key=session_key,
                   note=note, last_prompt_tokens=tokens, reason=reason)
    with contextlib.suppress(Exception):
        await gateway._fire_session_reset_hooks(source, session_key, old_sid, new_entry.session_id)
    with contextlib.suppress(Exception):
        from hermes_cli.lifecycle import invoke_hook
        invoke_hook("on_session_reset", session_id=new_entry.session_id, reason="session_handoff",
                    platform=_platform_of(source), old_session_id=old_sid, new_session_id=new_entry.session_id)
    logger.info("session-handoff: %s retired %s -> %s (%s, last_prompt_tokens=%d)",
                session_key, old_sid, new_entry.session_id, reason, tokens)
    return new_entry


async def on_pre_gateway_dispatch(event=None, gateway=None, session_store=None, **_kw):
    """Never rewrites or drops the event; only re-routes the key to a fresh session first."""
    try:
        if event is None or gateway is None or getattr(event, "internal", False):
            return None
        source = getattr(event, "source", None)
        settings = load_settings()
        if source is None or not settings.get("enabled", True) or not eligible_source(source, settings):
            return None
        text = (getattr(event, "text", "") or "").lstrip()
        if text.startswith("/"):
            return None
        store = getattr(gateway, "session_store", None)
        if store is None:
            return None
        key = gateway._session_key_for_source(source)
        lock = _KEY_LOCKS.setdefault(key, asyncio.Lock())
        async with lock:
            entry = store.lookup_by_session_key(key)
            if entry is None:
                await _stage_note_for_unrouted_key(store, source, key, settings)
                return None
            forced = key in _forced_keys()
            stale = False
            if not forced and int(getattr(entry, "last_prompt_tokens", 0) or 0) < int(settings["threshold_tokens"]):
                if int(getattr(entry, "last_prompt_tokens", 0) or 0) > 0:
                    await asyncio.to_thread(reset_chain, key)
                stale = await asyncio.to_thread(_ended_by_boundary, store, key, entry.session_id)
                if not stale:
                    return None
            if not _authorized(gateway, source):
                return None
            ok, reason = should_handoff(
                last_prompt_tokens=getattr(entry, "last_prompt_tokens", 0), settings=settings,
                running=bool(gateway._is_session_running(key)),
                live_delegation=_live_delegation(key, entry.session_id), forced=forced or stale,
                consecutive=await asyncio.to_thread(consecutive_handoffs, key))
            if stale and ok:
                reason = "row_already_ended"
            if not ok:
                if reason in ("turn_running", "live_delegation", "max_consecutive_handoffs"):
                    logger.info("session-handoff: deferring %s (%s)", key, reason)
                return None
            new_entry = await perform_handoff(gateway, source, key, entry, reason)
            if new_entry is not None and forced:
                _clear_forced_key(key)
    except Exception:
        logger.warning("session-handoff: pre_gateway_dispatch failed (message proceeds normally)", exc_info=True)
    return None


def on_pre_llm_call(session_id=None, is_first_turn=None, **_kw):
    try:
        sid = str(session_id or "")
        key = None
        if is_first_turn and sid:
            with _locked():
                has_by_key = bool(_read_ledger().get("pending_by_key"))
            if has_by_key:
                with contextlib.suppress(Exception):
                    key = session_key_of(str(_hermes_home() / "state.db"), sid)
        note = pop_pending_note(sid, key)
    except Exception:
        logger.warning("session-handoff: pending-note lookup failed", exc_info=True)
        return None
    if note:
        logger.info("session-handoff: delivered continuity note to %s", session_id)
        return {"context": note}
    return None


# ----------------------------------------------------------------------------------------------
# Sync path for cores whose gateway calls the sync ``invoke_hook`` (no ``lifecycle.ainvoke_hook``)
# ----------------------------------------------------------------------------------------------
# Those cores append an ``async def`` callback's coroutine to the results without awaiting it, so the
# async hook above never runs there. The sync twin does the same work with the store's sync API, on
# the gateway's event-loop thread: a few read-only SQLite reads plus one reset, like core ``/new``.


def _sync_key_lock(key: str) -> threading.Lock:
    with _SYNC_LOCKS_GUARD:
        return _SYNC_KEY_LOCKS.setdefault(key, threading.Lock())


_BACKGROUND: set = set()


async def _session_boundary_hooks(gateway: Any, source: Any, session_key: str, old_sid: str, new_sid: str) -> None:
    """What core ``/new`` fires at a session boundary: finalize the old session, then
    ``session:end`` and ``session:reset``. Uses the core helper when it exists."""
    fire = getattr(gateway, "_fire_session_reset_hooks", None)
    if callable(fire):
        await fire(source, session_key, old_sid, new_sid)
        return
    platform = _platform_of(source)
    finalize = getattr(gateway, "_finalize_session_off_loop", None)
    if callable(finalize):
        with contextlib.suppress(Exception):
            await finalize(session_id=old_sid, platform=platform, reason="new_session",
                           old_session_id=old_sid, new_session_id=new_sid)
    hooks = getattr(gateway, "hooks", None)
    if hooks is not None and callable(getattr(hooks, "emit", None)):
        payload = {"platform": platform, "user_id": getattr(source, "user_id", None), "session_key": session_key}
        await hooks.emit("session:end", dict(payload))
        await hooks.emit("session:reset", dict(payload))


def _schedule_boundary_hooks(gateway: Any, source: Any, session_key: str, old_sid: str, new_sid: str) -> None:
    """The sync hook runs on the gateway loop thread and cannot await: schedule the hooks on it."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run() -> None:
        try:
            await _session_boundary_hooks(gateway, source, session_key, old_sid, new_sid)
        except Exception:
            logger.warning("session-handoff: session boundary hooks failed", exc_info=True)

    task = loop.create_task(_run())
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


def perform_handoff_sync(gateway: Any, source: Any, session_key: str, entry: Any, reason: str) -> Optional[Any]:
    """Sync twin of :func:`perform_handoff` (core reset path, same ledger record)."""
    store = gateway.session_store
    old_sid = entry.session_id
    tokens = int(getattr(entry, "last_prompt_tokens", 0) or 0)
    note = _note_for_entry(store, source, session_key, entry)
    model_override = getattr(entry, "model_override", None)
    with contextlib.suppress(Exception):
        if gateway._is_session_running(session_key):
            logger.info("session-handoff: %s became busy; deferring", session_key)
            return None
    current = store.lookup_by_session_key(session_key)
    if current is None or current.session_id != old_sid:
        return None
    new_entry = store.reset_session(session_key)
    if new_entry is None:
        return None
    with contextlib.suppress(Exception):
        gateway._evict_cached_agent(session_key)
    if model_override:
        with contextlib.suppress(Exception):
            store.set_model_override(session_key, model_override)
    with contextlib.suppress(Exception):
        gateway._sync_telegram_topic_binding(source, new_entry, reason="session-handoff")
    record_handoff(new_session_id=new_entry.session_id, old_session_id=old_sid, session_key=session_key,
                   note=note, last_prompt_tokens=tokens, reason=reason)
    _schedule_boundary_hooks(gateway, source, session_key, old_sid, new_entry.session_id)
    with contextlib.suppress(Exception):
        from hermes_cli.lifecycle import invoke_hook
        invoke_hook("on_session_reset", session_id=new_entry.session_id, reason="session_handoff",
                    platform=_platform_of(source), old_session_id=old_sid, new_session_id=new_entry.session_id)
    logger.info("session-handoff: %s retired %s -> %s (%s, last_prompt_tokens=%d)",
                session_key, old_sid, new_entry.session_id, reason, tokens)
    return new_entry


def on_pre_gateway_dispatch_sync(event=None, gateway=None, session_store=None, **_kw):
    """Sync twin of :func:`on_pre_gateway_dispatch`. Never rewrites or drops the event."""
    try:
        if event is None or gateway is None or getattr(event, "internal", False):
            return None
        source = getattr(event, "source", None)
        settings = load_settings()
        if source is None or not settings.get("enabled", True) or not eligible_source(source, settings):
            return None
        if (getattr(event, "text", "") or "").lstrip().startswith("/"):
            return None
        store = getattr(gateway, "session_store", None)
        if store is None:
            return None
        key = gateway._session_key_for_source(source)
        with _sync_key_lock(key):
            entry = store.lookup_by_session_key(key)
            if entry is None:
                _stage_note_for_unrouted_key_sync(store, source, key, settings)
                return None
            forced = key in _forced_keys()
            stale = False
            tokens = int(getattr(entry, "last_prompt_tokens", 0) or 0)
            if not forced and tokens < int(settings["threshold_tokens"]):
                if tokens > 0:
                    reset_chain(key)
                stale = _ended_by_boundary(store, key, entry.session_id)
                if not stale:
                    return None
            if not _authorized(gateway, source):
                return None
            ok, reason = should_handoff(
                last_prompt_tokens=tokens, settings=settings,
                running=bool(gateway._is_session_running(key)),
                live_delegation=_live_delegation(key, entry.session_id), forced=forced or stale,
                consecutive=consecutive_handoffs(key))
            if stale and ok:
                reason = "row_already_ended"
            if not ok:
                if reason in ("turn_running", "live_delegation", "max_consecutive_handoffs"):
                    logger.info("session-handoff: deferring %s (%s)", key, reason)
                return None
            new_entry = perform_handoff_sync(gateway, source, key, entry, reason)
            if new_entry is not None and forced:
                _clear_forced_key(key)
    except Exception:
        logger.warning("session-handoff: pre_gateway_dispatch failed (message proceeds normally)", exc_info=True)
    return None


def core_awaits_async_hooks() -> bool:
    """True when the gateway awaits ``async def`` hook callbacks (``hermes_cli.lifecycle.ainvoke_hook``)."""
    try:
        from hermes_cli import lifecycle
    except Exception:
        return False
    return callable(getattr(lifecycle, "ainvoke_hook", None))


def register(ctx) -> None:
    global _CTX
    _CTX = ctx
    if core_awaits_async_hooks():
        ctx.register_hook("pre_gateway_dispatch", on_pre_gateway_dispatch)
    else:
        ctx.register_hook("pre_gateway_dispatch", on_pre_gateway_dispatch_sync)
        logger.info("session-handoff: core has no async hook dispatch; using the sync dispatch hook")
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
