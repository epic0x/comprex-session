"""Integration proof: run the REAL gateway SessionStore + plugin loader against a trimmed COPY of state.db.

Usage: HERMES_SRC=<path to the Hermes source tree> <hermes venv python> prove_on_copy.py <session_key> [--force]
       [--end-first | --end-live]
The live state.db is read from $HERMES_HOME/state.db (default ~/.hermes/state.db).
Copies schema + the routed session row, its messages and its gateway_routing row into a temp
HERMES_HOME, loads the plugin through hermes_cli.plugins (same loader as the gateway), fires
pre_gateway_dispatch with a synthetic inbound event, then resolves the route with the real
get_or_create_session (what the gateway does next) and fires pre_llm_call for the new session id.
Prints only ids, counts and the note (no secrets). Never touches the live state.db (read-only attach).
"""
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
LIVE = str(HERMES_HOME / "state.db")
HERMES_SRC = os.environ.get("HERMES_SRC", "")
PLUGIN_DIR = Path(__file__).resolve().parent.parent


def build_copy(home: Path, session_key: str) -> dict:
    src = sqlite3.connect(f"file:{LIVE}?mode=ro", uri=True)
    row = src.execute("SELECT scope, entry_json FROM gateway_routing WHERE session_key = ?", (session_key,)).fetchone()
    if row is None:
        raise SystemExit("no routing row for key")
    entry = json.loads(row[1])
    sid = entry["session_id"]
    dst_path = home / "state.db"
    dst = sqlite3.connect(f"file:{dst_path}", uri=True)
    for (sql,) in src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL "
                              "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'"):
        dst.execute(sql)
    for (sql,) in src.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL "
                              "AND tbl_name NOT LIKE '%_fts%'"):
        try:
            dst.execute(sql)
        except sqlite3.Error:
            pass
    dst.commit()
    dst.execute("ATTACH DATABASE ? AS live", (f"file:{LIVE}?mode=ro",))
    dst.execute("INSERT INTO sessions SELECT * FROM live.sessions WHERE id = ?", (sid,))
    dst.execute("INSERT INTO messages SELECT * FROM live.messages WHERE session_id = ?", (sid,))
    with_hash = dst.execute("SELECT system_prompt_hash FROM sessions WHERE id=?", (sid,)).fetchone()[0]
    if with_hash:
        dst.execute("INSERT OR IGNORE INTO system_prompts SELECT * FROM live.system_prompts WHERE hash=?", (with_hash,))
    for (meta_tbl,) in dst.execute("SELECT name FROM live.sqlite_master WHERE type='table' AND name IN ('meta','schema_version','state_meta')"):
        dst.execute(f"INSERT OR IGNORE INTO {meta_tbl} SELECT * FROM live.{meta_tbl}")
    scope = str(home / "sessions")
    dst.execute("INSERT INTO gateway_routing(scope, session_key, entry_json, updated_at) VALUES (?,?,?,strftime('%s','now'))",
                (scope, session_key, row[1]))
    dst.commit()
    dst.execute("DETACH DATABASE live")
    n = dst.execute("SELECT count(*) FROM messages").fetchone()[0]
    dst.close()
    return {"session_id": sid, "entry": entry, "messages_copied": n}


async def main(session_key: str, force: bool) -> None:
    home = Path(tempfile.mkdtemp(prefix="handoff-proof-"))
    os.environ["HERMES_HOME"] = str(home)
    (home / "sessions").mkdir()
    (home / "plugins").mkdir()
    os.symlink(PLUGIN_DIR, home / "plugins" / "session-handoff")
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - session-handoff\n")
    info = build_copy(home, session_key)
    if force:
        (home / "session-handoff").mkdir(exist_ok=True)
        (home / "session-handoff" / "force.json").write_text(json.dumps({"session_keys": [session_key]}))
    old_sid = info["session_id"]
    if "--end-first" in sys.argv:  # simulate an operator's out-of-band end_session(..., 'session_reset')
        _c = sqlite3.connect(home / "state.db"); _c.execute("UPDATE sessions SET ended_at=strftime('%s','now'), end_reason='session_reset' WHERE id=?", (old_sid,)); _c.commit(); _c.close()
        print("ended old row out-of-band first")
    print("copy:", {"home": "<tmp>", "old_session_id": old_sid, "messages_copied": info["messages_copied"],
                    "last_prompt_tokens": info["entry"].get("last_prompt_tokens")})

    if HERMES_SRC:
        sys.path.insert(0, HERMES_SRC)
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore, AsyncSessionStore, SessionSource
    from gateway.config import Platform
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from hermes_cli.lifecycle import ainvoke_hook, invoke_hook

    discover_plugins(force=True)
    print("plugins loaded:", sorted(get_plugin_manager()._plugins))

    store = SessionStore(home / "sessions", GatewayConfig(sessions_dir=home / "sessions"))
    entry = store.lookup_by_session_key(session_key)
    print("route before:", entry.session_id if entry else None)
    if "--end-live" in sys.argv:  # out-of-band end while the gateway keeps running (no restart)
        _c = sqlite3.connect(home / "state.db"); _c.execute("UPDATE sessions SET ended_at=strftime('%s','now'), end_reason='session_reset' WHERE id=?", (old_sid,)); _c.commit(); _c.close()
        print("ended old row out-of-band while store is live")
    from gateway.session import SessionEntry
    origin = entry.origin if entry else SessionEntry.from_dict(info["entry"]).origin

    class FakeRunner:  # only the runner surface the plugin touches
        session_store = store
        async_session_store = AsyncSessionStore(store)
        def _session_key_for_source(self, s): return store._generate_session_key(s)
        def _is_session_running(self, k): return False
        def _is_user_authorized_for_source(self, s): return True
        def _evict_cached_agent(self, k): pass
        def _sync_telegram_topic_binding(self, *a, **k): pass
        async def _fire_session_reset_hooks(self, *a, **k): pass

    class Ev:
        internal = False
        text = "next message in the thread (synthetic, copy only)"
        source = origin

    print("derived key matches:", store._generate_session_key(origin) == session_key)
    await ainvoke_hook("pre_gateway_dispatch", event=Ev(), gateway=FakeRunner(), session_store=store)
    # what the gateway does next for that same message:
    new_entry = store.get_or_create_session(origin)
    new_sid = new_entry.session_id
    print("route after:", new_sid, "is_fresh_reset:", new_entry.is_fresh_reset)
    con = sqlite3.connect(home / "state.db")
    print("old row:", con.execute("SELECT id, ended_at IS NOT NULL, end_reason FROM sessions WHERE id=?", (old_sid,)).fetchone())
    print("new row:", con.execute("SELECT id, parent_session_id, source, chat_type, ended_at FROM sessions WHERE id=?", (new_sid,)).fetchone())
    con.close()
    res = invoke_hook("pre_llm_call", session_id=new_sid, task_id="t", turn_id="1", user_message=Ev.text,
                      conversation_history=[], is_first_turn=True, model="m", platform=origin.platform.value,
                      parent_session_id="", sender_id="")
    ctx = "\n\n".join(r["context"] for r in res if isinstance(r, dict) and r.get("context"))
    from agent.turn_context import compose_user_api_content
    first_prompt = compose_user_api_content(Ev.text, "", ctx)
    print("first prompt contains old id:", old_sid in (first_prompt or ""))
    print("---- first user prompt (api_content) ----")
    print(first_prompt)
    res2 = invoke_hook("pre_llm_call", session_id=new_sid, task_id="t", turn_id="2", user_message="x",
                       conversation_history=[], is_first_turn=False, model="m", platform="", parent_session_id="",
                       sender_id="")
    print("second turn note present:", any(isinstance(r, dict) and r.get("context") for r in res2))
    shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], "--force" in sys.argv))
