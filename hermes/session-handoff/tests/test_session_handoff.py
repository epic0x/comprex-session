"""Unit tests for session-handoff.

Run from hermes/session-handoff: python3 -m unittest discover -s tests
No Hermes install is needed: the tests import only the pure parts of the plugin.
"""
import importlib.util
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("session_handoff", HERE / "__init__.py")
sh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sh)


def src(platform, chat_type="thread", thread_id="t1"):
    return types.SimpleNamespace(platform=types.SimpleNamespace(value=platform), chat_type=chat_type,
                                 thread_id=thread_id)


S = dict(sh.DEFAULTS)


class ThresholdTests(unittest.TestCase):
    def test_below(self):
        self.assertEqual(sh.should_handoff(last_prompt_tokens=119_999, settings=S, running=False,
                                           live_delegation=False), (False, "below_threshold"))

    def test_at_threshold(self):
        ok, why = sh.should_handoff(last_prompt_tokens=120_000, settings=S, running=False, live_delegation=False)
        self.assertTrue(ok)
        self.assertEqual(why, "threshold:120000")

    def test_never_mid_turn(self):
        self.assertEqual(sh.should_handoff(last_prompt_tokens=250_000, settings=S, running=True,
                                           live_delegation=False), (False, "turn_running"))

    def test_waits_for_delegation(self):
        self.assertEqual(sh.should_handoff(last_prompt_tokens=250_000, settings=S, running=False,
                                           live_delegation=True), (False, "live_delegation"))

    def test_forced_and_disabled(self):
        self.assertEqual(sh.should_handoff(last_prompt_tokens=10, settings=S, running=False,
                                           live_delegation=False, forced=True), (True, "forced"))
        off = dict(S, enabled=False)
        self.assertEqual(sh.should_handoff(last_prompt_tokens=999_999, settings=off, running=False,
                                           live_delegation=False, forced=True), (False, "disabled"))

    def test_custom_threshold_and_none(self):
        s = dict(S, threshold_tokens=50_000)
        self.assertTrue(sh.should_handoff(last_prompt_tokens=50_001, settings=s, running=False,
                                          live_delegation=False)[0])
        self.assertFalse(sh.should_handoff(last_prompt_tokens=None, settings=s, running=False,
                                           live_delegation=False)[0])

    def test_consecutive_cap(self):
        self.assertEqual(sh.should_handoff(last_prompt_tokens=200_000, settings=S, running=False,
                                           live_delegation=False, consecutive=2), (True, "threshold:200000"))
        self.assertEqual(sh.should_handoff(last_prompt_tokens=200_000, settings=S, running=False,
                                           live_delegation=False, consecutive=3),
                         (False, "max_consecutive_handoffs"))
        self.assertTrue(sh.should_handoff(last_prompt_tokens=200_000, settings=S, running=False,
                                          live_delegation=False, forced=True, consecutive=99)[0])
        uncapped = dict(S, max_consecutive_handoffs=0)
        self.assertTrue(sh.should_handoff(last_prompt_tokens=200_000, settings=uncapped, running=False,
                                          live_delegation=False, consecutive=99)[0])

    def test_eligibility(self):
        self.assertTrue(sh.eligible_source(src("discord"), S))
        self.assertFalse(sh.eligible_source(src("discord", "group", None), S))
        self.assertFalse(sh.eligible_source(src("discord", "dm", None), S))
        self.assertTrue(sh.eligible_source(src("telegram", "dm", None), S))
        for p in ("cron", "oneshot", "cli", "slack", "api_server"):
            self.assertFalse(sh.eligible_source(src(p), S), p)


ROWS = [  # newest first
    {"id": 10, "role": "assistant", "content": "Merged https://github.com/octo-org/example/pull/42 and "
     "ticket PROJ-123 is done. Also see octo-org/widgets#7.",
     "timestamp": 0},
    {"id": 9, "role": "assistant", "content": "", "timestamp": 0},
    {"id": 8, "role": "user", "content": "[Replying to: \"old text\"]\n\nplease ship the calendar fix",
     "timestamp": 0},
    {"id": 7, "role": "user", "content": "older ask", "timestamp": 0},
]


class NoteTests(unittest.TestCase):
    def test_note_contents(self):
        n = sh.build_note(old_session_id="20261202_174805_abc", thread_title="Calendar: X posts",
                          rows=ROWS, last_prompt_tokens=255_524, message_count=324,
                          work_item_patterns=[r"\b[A-Z][A-Z0-9]+-\d+\b"])
        self.assertIn("continues session 20261202_174805_abc", n)
        self.assertIn('thread "Calendar: X posts"', n)
        self.assertIn('session_id="20261202_174805_abc"', n)
        self.assertIn("~255,524 prompt tokens", n)
        self.assertIn("(msg 8): please ship the calendar fix", n)
        self.assertNotIn("Replying to", n)
        self.assertIn("(msg 10): Merged", n)
        self.assertIn("https://github.com/octo-org/example/pull/42", n)
        self.assertIn("Work item ids seen recently: PROJ-123", n)
        self.assertIn("Other refs seen recently: octo-org/widgets#7", n)
        self.assertTrue(n.startswith("[System note: Session handoff (comprex session). You are the Handoff agent"))
        self.assertTrue(n.endswith("]"))

    def test_deterministic_and_bounded(self):
        big = [{"id": 1, "role": "assistant", "content": "x" * 50_000, "timestamp": 0},
               {"id": 0, "role": "user", "content": "y" * 50_000, "timestamp": 0}]
        a = sh.build_note(old_session_id="s", thread_title="t", rows=big)
        b = sh.build_note(old_session_id="s", thread_title="t", rows=big)
        self.assertEqual(a, b)
        self.assertLess(len(a), 2500)

    def test_no_work_item_patterns_by_default(self):
        n = sh.build_note(old_session_id="s", thread_title="t", rows=ROWS)
        self.assertNotIn("Work item ids", n)
        self.assertIn("octo-org/widgets#7", n)
        bad = sh.build_note(old_session_id="s", thread_title="t", rows=ROWS, work_item_patterns=["(unclosed"])
        self.assertNotIn("Work item ids", bad)

    def test_empty_rows(self):
        n = sh.build_note(old_session_id="s1", thread_title="", rows=[])
        self.assertIn("continues session s1", n)
        self.assertIn('thread "untitled"', n)

    def test_note_names_handoff_agent_and_lists_sub_agents(self):
        subs = [{"id": "deleg_abc", "state": "running", "delivery": "pending",
                 "goals": ["Build the preview site in worktrees/preview"]}]
        n = sh.build_note(old_session_id="s", thread_title="t", rows=[], sub_agents=subs)
        self.assertIn("You are the Handoff agent", n)
        self.assertIn("not a sub-agent", n)
        self.assertIn("comprex session", n)
        self.assertIn("deleg_abc (running, delivery pending): Build the preview site", n)
        self.assertIn("do NOT start the same work yourself", n)
        self.assertNotIn("Sub-agents this chat dispatched", sh.build_note(old_session_id="s", thread_title="t", rows=[]))

    def test_sub_agents_for_key_reads_undelivered_only(self):
        import sqlite3, tempfile, os, json as _j
        d = tempfile.mkdtemp(); db = os.path.join(d, "state.db")
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE async_delegations (delegation_id TEXT, origin_session TEXT, state TEXT, "
                  "delivery_state TEXT, dispatched_at REAL, task_json TEXT)")
        rows = [("d1", "k", "running", "pending", 3.0, _j.dumps({"goals": ["live job"]})),
                ("d2", "k", "completed", "delivered", 2.0, _j.dumps({"goals": ["old job"]})),
                ("d3", "k", "completed", "pending", 1.0, _j.dumps({"tasks": [{"goal": "done, not delivered"}]})),
                ("d4", "other", "running", "pending", 4.0, "{}")]
        c.executemany("INSERT INTO async_delegations VALUES (?,?,?,?,?,?)", rows); c.commit(); c.close()
        got = sh.sub_agents_for_key("k", db_path=db)
        self.assertEqual([g["id"] for g in got], ["d1", "d3"])
        self.assertEqual(got[1]["goals"], ["done, not delivered"])
        self.assertEqual(sh.sub_agents_for_key("", db_path=db), [])

    def test_multimodal_json_content(self):
        rows = [{"id": 3, "role": "user", "content": '[{"type":"text","text":"look at this"}]', "timestamp": 0}]
        self.assertIn("look at this", sh.build_note(old_session_id="s", thread_title="t", rows=rows))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_HOME"] = self.tmp.name
        sys.modules.pop("hermes_constants", None)
        sh._hermes_home = lambda: Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_shot_and_survives_reload(self):
        sh.record_handoff(new_session_id="new1", old_session_id="old1", session_key="k", note="NOTE",
                          last_prompt_tokens=130_000, reason="threshold:130000")
        # a fresh module instance (= gateway restart) still finds it
        spec2 = importlib.util.spec_from_file_location("sh2", HERE / "__init__.py")
        sh2 = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(sh2)
        sh2._hermes_home = lambda: Path(self.tmp.name)
        self.assertEqual(sh2.on_pre_llm_call(session_id="other"), None)
        self.assertEqual(sh2.on_pre_llm_call(session_id="new1"), {"context": "NOTE"})
        self.assertIsNone(sh2.on_pre_llm_call(session_id="new1"))
        led = sh2._read_ledger()
        self.assertEqual(led["handoffs"][0]["old_session_id"], "old1")
        self.assertIsNotNone(led["handoffs"][0]["delivered_at"])

    def test_chain_counter(self):
        self.assertEqual(sh.consecutive_handoffs("k"), 0)
        for i in range(2):
            sh.record_handoff(new_session_id=f"n{i}", old_session_id=f"o{i}", session_key="k", note="N",
                              last_prompt_tokens=1, reason="threshold:1")
        self.assertEqual(sh.consecutive_handoffs("k"), 2)
        self.assertEqual(sh.consecutive_handoffs("other"), 0)
        sh.reset_chain("k")
        self.assertEqual(sh.consecutive_handoffs("k"), 0)

    def test_by_key_fallback_one_shot(self):
        with sh._locked():
            d = sh._read_ledger()
            d["pending_by_key"] = {"k1": {"old_session_id": "old9", "note": "KEYNOTE", "created_at": 1}}
            sh._write_ledger(d)
        self.assertIsNone(sh.pop_pending_note("old9", "k1"))  # never back into the ended session itself
        self.assertEqual(sh.pop_pending_note("new9", "k1"), "KEYNOTE")
        self.assertIsNone(sh.pop_pending_note("new10", "k1"))
        h = sh._read_ledger()["handoffs"][-1]
        self.assertEqual((h["old_session_id"], h["new_session_id"]), ("old9", "new9"))

    def test_read_rows_from_db(self):
        db = Path(self.tmp.name) / "s.db"
        c = sqlite3.connect(db)
        c.execute("create table messages (id integer primary key, session_id text, role text, content text, timestamp real)")
        c.execute("create table sessions (id text, title text, display_name text, message_count int, parent_session_id text)")
        c.executemany("insert into messages(session_id, role, content, timestamp) values (?,?,?,0)",
                      [("a", "user", "u1"), ("a", "tool", "t"), ("a", "assistant", "a1"), ("b", "user", "zz")])
        c.execute("insert into sessions values ('a','T','D',3,NULL)")
        c.commit(); c.close()
        rows = sh.read_recent_rows(str(db), "a", 10)
        self.assertEqual([r["role"] for r in rows], ["assistant", "user"])
        self.assertEqual(sh.session_meta(str(db), "a")["title"], "T")


class _Store:
    """Sync SessionStore stand-in: the calls the plugin makes on cores without async hook dispatch."""

    def __init__(self, tokens):
        self.entry = types.SimpleNamespace(session_id="old1", last_prompt_tokens=tokens, display_name="T",
                                           model_override={"model": "m"})
        self._db = None
        self.resets, self.overrides = [], []

    def lookup_by_session_key(self, key):
        return self.entry

    def reset_session(self, key):
        self.resets.append(key)
        self.entry = types.SimpleNamespace(session_id="new1", last_prompt_tokens=0, display_name="T",
                                           model_override=None)
        return self.entry

    def set_model_override(self, key, override):
        self.overrides.append(override)


class _Gateway:
    def __init__(self, store, running=False, authorized=True):
        self.session_store, self._running, self._authorized = store, running, authorized

    def _session_key_for_source(self, source):
        return "agent:main:discord:thread:c:t1"

    def _is_session_running(self, key):
        return self._running

    def _is_user_authorized(self, source):  # older cores: no _is_user_authorized_for_source
        return self._authorized


class SyncDispatchTests(unittest.TestCase):
    """Cores whose gateway calls the sync invoke_hook never await an async callback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._home = sh._hermes_home
        sh._hermes_home = lambda: Path(self.tmp.name)

    def tearDown(self):
        sh._hermes_home = self._home
        self.tmp.cleanup()

    def _event(self, text="next"):
        return types.SimpleNamespace(source=types.SimpleNamespace(
            platform=types.SimpleNamespace(value="discord"), chat_type="thread", thread_id="t1",
            chat_name="T", user_id="u"), text=text, internal=False)

    def test_sync_hook_is_plain_function(self):
        import inspect
        self.assertFalse(inspect.iscoroutinefunction(sh.on_pre_gateway_dispatch_sync))
        self.assertTrue(inspect.iscoroutinefunction(sh.on_pre_gateway_dispatch))

    def test_register_picks_the_hook_the_core_can_run(self):
        hooks = {}
        ctx = types.SimpleNamespace(register_hook=lambda name, cb: hooks.__setitem__(name, cb),
                                    get_config=lambda k, d=None: d)
        real = sh.core_awaits_async_hooks
        try:
            sh.core_awaits_async_hooks = lambda: False
            sh.register(ctx)
            self.assertIs(hooks["pre_gateway_dispatch"], sh.on_pre_gateway_dispatch_sync)
            sh.core_awaits_async_hooks = lambda: True
            sh.register(ctx)
            self.assertIs(hooks["pre_gateway_dispatch"], sh.on_pre_gateway_dispatch)
            self.assertIs(hooks["pre_llm_call"], sh.on_pre_llm_call)
        finally:
            sh.core_awaits_async_hooks = real
            sh._CTX = None

    def test_sync_handoff_over_threshold(self):
        store = _Store(150_000)
        self.assertIsNone(sh.on_pre_gateway_dispatch_sync(event=self._event(), gateway=_Gateway(store)))
        self.assertEqual(store.resets, ["agent:main:discord:thread:c:t1"])
        self.assertEqual(store.overrides, [{"model": "m"}])
        note = sh.on_pre_llm_call(session_id="new1", is_first_turn=True)["context"]
        self.assertIn("continues session old1", note)

    def test_sync_skips_below_threshold_running_slash_and_unauthorized(self):
        for store, gw, ev in ((_Store(100), None, self._event()),
                              (_Store(150_000), "running", self._event()),
                              (_Store(150_000), None, self._event("/new")),
                              (_Store(150_000), "denied", self._event())):
            g = _Gateway(store, running=gw == "running", authorized=gw != "denied")
            sh.on_pre_gateway_dispatch_sync(event=ev, gateway=g)
            self.assertEqual(store.resets, [])


if __name__ == "__main__":
    unittest.main()
