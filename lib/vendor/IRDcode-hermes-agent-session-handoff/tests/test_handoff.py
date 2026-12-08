#!/usr/bin/env python3
"""Tests for the export, the naming, the plugin hook, and the installer.

    python tests/test_handoff.py

Builds throwaway session stores and asserts on real output. Nothing here touches
your Hermes install, creates a session, or calls a model.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skill" / "long-session-handoff" / "scripts"
PLUGIN = ROOT / "plugin" / "session-weight-watch" / "__init__.py"

sys.path.insert(0, str(SCRIPTS))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sw = load(SCRIPTS / "session_weight.py", "session_weight_t")
dump = load(SCRIPTS / "dump_parent_session.py", "dump_t")
ho = load(SCRIPTS / "handoff.py", "handoff_t")
watch = load(PLUGIN, "watch_t")

PASS, FAIL = [], []


class tmpdir:
    def __enter__(self):
        self.path = tempfile.mkdtemp()
        return self.path

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def check(label, got, want):
    if got == want:
        PASS.append(label)
    else:
        FAIL.append("%s\n    got  %r\n    want %r" % (label, got, want))


def check_true(label, got):
    check(label, bool(got), True)


SCHEMA = """
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, source TEXT, title TEXT, display_name TEXT,
  model TEXT, model_config TEXT, message_count INTEGER, tool_call_count INTEGER,
  api_call_count INTEGER, input_tokens INTEGER, started_at REAL,
  last_activity_at REAL, end_reason TEXT, ended_at REAL,
  parent_session_id TEXT, cwd TEXT, git_branch TEXT, system_prompt_hash TEXT,
  archived INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0
);
CREATE TABLE messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT,
  tool_calls TEXT, tool_name TEXT, reasoning TEXT, reasoning_content TEXT,
  timestamp REAL, active INTEGER DEFAULT 1, compacted INTEGER DEFAULT 0
);
CREATE INDEX idx_messages_session ON messages(session_id);
CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
CREATE TABLE session_turn_leases (
  conversation_id TEXT PRIMARY KEY, holder TEXT, acquired_at REAL, expires_at REAL
);
"""


def make_home(tmp, rows, *, sid="p1", title="Parent session", model="test/model",
              window=1_000_000, mc=None):
    home = Path(tmp)
    (home / "context_length_cache.yaml").write_text(
        "context_lengths:\n  %s@: %d\n" % (model, window), encoding="utf-8")
    (home / "config.yaml").write_text(
        "compression:\n  enabled: true\n  threshold: 0.5\n", encoding="utf-8")
    con = sqlite3.connect(str(home / "state.db"))
    con.executescript(SCHEMA)
    con.execute("INSERT INTO system_prompts VALUES ('h1', 'system prompt text')")
    con.execute(
        "INSERT INTO sessions (id, source, title, model, model_config, message_count,"
        " tool_call_count, api_call_count, input_tokens, started_at, last_activity_at,"
        " cwd, system_prompt_hash, archived, hidden)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'h1',0,0)",
        (sid, "desktop", title, model, json.dumps(mc or {}), len(rows), 5, 10,
         100000, 1_000_000.0, 1_010_000.0, str(home)))
    for i, row in enumerate(rows):
        con.execute(
            "INSERT INTO messages (session_id, role, content, tool_calls, tool_name,"
            " timestamp, active, compacted) VALUES (?,?,?,?,?,?,?,?)",
            (sid, row.get("role", "user"), row.get("content", ""),
             row.get("tool_calls"), row.get("tool_name"),
             1_000_000.0 + i * 30, row.get("active", 1), row.get("compacted", 0)))
    con.commit()
    con.close()
    return home


# ------------------------------------------------------------------- export
def test_export_files_and_counts():
    with tmpdir() as tmp:
        rows = [
            {"role": "user", "content": "first instruction"},
            {"role": "assistant", "content": "D" * 500},
            {"role": "tool", "tool_name": "terminal", "content": "x" * 2000},
            {"role": "user", "content": "first instruction"},        # duplicate
            {"role": "user", "content": "second instruction"},
            {"role": "assistant", "content": "short"},               # under 400
        ]
        home = make_home(tmp, rows)
        out = home / "export"
        os.environ["HERMES_HOME"] = str(home)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = dump.main(["p1", str(out)])
            check("export exits clean", code, 0)
            for name in ("01-user-messages.md", "02-decisions.md",
                         "03-full-transcript.txt", "04-index.json"):
                check_true("wrote %s" % name, (out / name).exists())
            check("no 05 when nothing was compacted",
                  (out / "05-dropped-context.md").exists(), False)

            index = json.loads((out / "04-index.json").read_text(encoding="utf-8"))
            check("unique user messages deduped", index["user_unique"], 2)
            check("duplicate collapsed", index["user_duplicates_collapsed"], 1)
            check("long assistant messages only", index["assistant_long_unique"], 1)
            check("live rows", index["rows_live"], 6)
            check_true("weight recorded at export",
                       index["weight_at_export"].get("wall") == 500_000)

            text = (out / "01-user-messages.md").read_text(encoding="utf-8")
            check("both unique user messages present",
                  ("first instruction" in text and "second instruction" in text), True)
            check("duplicate not repeated", text.count("first instruction"), 1)

            full = (out / "03-full-transcript.txt").read_text(encoding="utf-8")
            check_true("tool payload clipped in 03", "(+" in full and "chars)" in full)
        finally:
            os.environ.pop("HERMES_HOME", None)


def test_export_recovers_compacted_rows():
    """File 05 is the point of the Hermes port: compaction archives, not deletes."""
    with tmpdir() as tmp:
        rows = (
            [{"role": "user", "content": "OLD ASK ONLY IN ARCHIVE",
              "active": 0, "compacted": 1},
             {"role": "assistant", "content": "A" * 600, "active": 0, "compacted": 1},
             {"role": "tool", "tool_name": "terminal", "content": "measured 42",
              "active": 0, "compacted": 1},
             {"role": "user", "content": "[CONTEXT COMPACTION -- REFERENCE ONLY] summary"},
             {"role": "user", "content": "live ask"}]
        )
        home = make_home(tmp, rows)
        out = home / "export"
        os.environ["HERMES_HOME"] = str(home)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                dump.main(["p1", str(out)])
            check_true("05 written", (out / "05-dropped-context.md").exists())
            dropped = (out / "05-dropped-context.md").read_text(encoding="utf-8")
            check_true("archived user message recovered", "OLD ASK ONLY IN ARCHIVE" in dropped)
            check_true("archived tool measurement recovered", "measured 42" in dropped)

            users = (out / "01-user-messages.md").read_text(encoding="utf-8")
            check_true("01 flags archive-only asks",
                       "no longer see" in users and "OLD ASK ONLY IN ARCHIVE" in users)

            index = json.loads((out / "04-index.json").read_text(encoding="utf-8"))
            check("compacted-away rows counted", index["rows_compacted_away"], 3)
            check("archive-only user messages counted",
                  index["user_recovered_from_archive"], 1)

            out2 = home / "export2"
            with redirect_stdout(io.StringIO()):
                dump.main(["p1", str(out2), "--no-dropped"])
            check("--no-dropped honoured", (out2 / "05-dropped-context.md").exists(), False)
        finally:
            os.environ.pop("HERMES_HOME", None)


def test_export_bad_input():
    with tmpdir() as tmp:
        home = make_home(tmp, [{"role": "user", "content": "hi"}])
        os.environ["HERMES_HOME"] = str(home)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = dump.main(["nosuchsession"])
            check("unknown id exits 1", code, 1)
            check_true("and lists recent sessions", "recent sessions" in buf.getvalue())

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = dump.main(["p1", "--profile", "ghost"])
            check("missing profile store exits 1", code, 1)
            check_true("no directory named after the profile flag",
                       not (Path.cwd() / "ghost").exists())
        finally:
            os.environ.pop("HERMES_HOME", None)


# ------------------------------------------------------------------- naming
class FakeCon:
    def __init__(self, titles):
        self.titles = titles

    def execute(self, query, params=()):
        class Result:
            def __init__(self, titles):
                self._titles = titles

            def fetchall(self):
                return [{"title": t} for t in self._titles]
        return Result(self.titles)


def test_continuation_naming():
    cases = [
        ("Refactor auth", [], "Refactor auth (cont. 2)"),
        ("Refactor auth (cont. 2)", [], "Refactor auth (cont. 3)"),
        ("Refactor auth (cont. 9)", [], "Refactor auth (cont. 10)"),
        # Persian: ZWNJ and Persian letters -> Persian marker and Persian digits
        ("\u0631\u0628\u0627\u062a \u062b\u0628\u062a\u200c\u0646\u0627\u0645", [],
         "\u0631\u0628\u0627\u062a \u062b\u0628\u062a\u200c\u0646\u0627\u0645 "
         "\u2014 \u0627\u062f\u0627\u0645\u0647 \u06f2"),
        # existing Persian marker is incremented, not stacked
        ("\u067e\u0631\u0648\u0698\u0647 \u2014 \u0627\u062f\u0627\u0645\u0647 \u06f3", [],
         "\u067e\u0631\u0648\u0698\u0647 \u2014 \u0627\u062f\u0627\u0645\u0647 \u06f4"),
        # Arabic: Arabic marker and Arabic-Indic digits
        ("\u062a\u062d\u0644\u064a\u0644 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a", [],
         "\u062a\u062d\u0644\u064a\u0644 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a "
         "(\u0627\u0644\u062c\u0632\u0621 \u0662)"),
        ("\u91cd\u6784\u767b\u5f55\u6d41\u7a0b", [],
         "\u91cd\u6784\u767b\u5f55\u6d41\u7a0b \uff08\u7eed 2\uff09"),
        ("\u30ed\u30b0\u30a4\u30f3\u6539\u4fee", [],
         "\u30ed\u30b0\u30a4\u30f3\u6539\u4fee \uff08\u7d9a\u304d 2\uff09"),
    ]
    for title, existing, want in cases:
        check("name: %s" % title, ho.next_title(FakeCon(existing), title), want)

    check("sibling continuation bumps the number",
          ho.next_title(FakeCon(["Work (cont. 2)", "Work (cont. 5)"]), "Work"),
          "Work (cont. 6)")
    check("explicit title wins",
          ho.next_title(FakeCon([]), "Work", override="My name"), "My name")
    check("explicit marker wins",
          ho.next_title(FakeCon([]), "Work", marker="[part {n}]"), "Work [part 2]")
    check("untitled parent still names something",
          ho.next_title(FakeCon([]), None), "session (cont. 2)")

    # Numerals: Persian and Arabic share letters, so the split must hold.
    check("persian detected via ZWNJ",
          ho._arabic_script_language("\u062a\u0633\u062a\u200c\u0647\u0627"), "fa")
    check("arabic detected via yeh/kaf",
          ho._arabic_script_language("\u0645\u0631\u0627\u062c\u0639\u0629 "
                                     "\u0627\u0644\u0643\u0648\u062f"), "ar")
    check("latin is neither", ho._arabic_script_language("plain text"), None)
    check("persian digits parsed", ho._to_int("\u06f1\u06f2"), 12)
    check("arabic digits parsed", ho._to_int("\u0663"), 3)
    check("fullwidth digits parsed", ho._to_int("\uff11\uff10"), 10)


def test_seed_prompt_names_the_transcript():
    with tmpdir() as tmp:
        out = Path(tmp)
        (out / "01-user-messages.md").write_text("x", encoding="utf-8")
        prompt = ho.build_seed_prompt(
            out, brief=None,
            index={"rows_live": 800, "user_unique": 26, "rows_compacted_away": 120})
        check_true("names 01 explicitly", "01-user-messages.md" in prompt)
        check_true("names 02 explicitly", "02-decisions.md" in prompt)
        check_true("demands the counts", "26" in prompt and "800" in prompt)
        check_true("mentions the recovered rows", "05-dropped-context.md" in prompt)
        check_true("forbids starting work",
                   "start no work" in prompt or "Do not begin" in prompt)
        check_true("transcript beats the brief", "TRANSCRIPT is right" in prompt)

        prompt = ho.build_seed_prompt(out, brief="/x/brief.md", index={})
        check_true("includes the brief when given", "brief.md" in prompt)


# -------------------------------------------------------------- chain + state
def test_chain_and_suppression():
    with tmpdir() as tmp:
        home = Path(tmp)
        (home / "runtime").mkdir()
        os.environ["HERMES_HOME"] = str(home)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                path = ho.record_chain(None, {"parent": "p1", "child": "c1"})
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            check("chain recorded", data["chains"][0]["child"], "c1")

            with redirect_stdout(buf):
                ho.record_chain(None, {"parent": "c1", "child": "c2"})
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            check("chain appends, never overwrites", len(data["chains"]), 2)

            with redirect_stdout(buf):
                spath = ho.suppress_parent_notice(None, "p1", "c1", "Child title")
            state = json.loads(Path(spath).read_text(encoding="utf-8"))
            check("parent suppressed after handoff", state["p1"]["suppressed"], True)
            check_true("and says why", "c1" in state["p1"]["why"])
        finally:
            os.environ.pop("HERMES_HOME", None)


# ------------------------------------------------------------------- plugin
def test_plugin_skips_what_it_must():
    watch._sw = sw
    watch._sw_tried = True
    check("no session id -> None", watch._on_pre_llm_call(platform="cli"), None)
    check("subagent -> None",
          watch._on_pre_llm_call(session_id="s", platform="subagent"), None)
    check("cron platform -> None",
          watch._on_pre_llm_call(session_id="s", platform="cron"), None)
    check("cron id -> None",
          watch._on_pre_llm_call(session_id="cron_x_1", platform="cli"), None)
    check("delegated child -> None",
          watch._on_pre_llm_call(session_id="s", platform="cli",
                                 parent_session_id="p"), None)


def test_plugin_fires_only_when_heavy():
    watch._sw = sw
    watch._sw_tried = True
    with tmpdir() as tmp:
        # A 1M window -> 500,000 wall. Light session first.
        home = make_home(tmp, [{"role": "user", "content": "hi"}], sid="light")
        (home / "runtime").mkdir(exist_ok=True)
        os.environ["HERMES_HOME"] = str(home)
        watch._state = None
        try:
            result = watch._on_pre_llm_call(
                session_id="light", platform="desktop",
                conversation_history=[{"role": "user", "content": "hi"}])
            check("light session does not fire", result, None)

            # Now a heavy one: ~460,000 tokens of live history (92% of the wall).
            con = sqlite3.connect(str(home / "state.db"))
            con.execute(
                "INSERT INTO sessions (id, source, title, model, model_config,"
                " message_count, tool_call_count, api_call_count, input_tokens,"
                " started_at, last_activity_at, system_prompt_hash, archived, hidden)"
                " VALUES ('heavy','desktop','Heavy','test/model','{}',10,300,50,"
                " 100000, 1000000.0, 1020000.0, 'h1', 0, 0)")
            con.commit()
            con.close()
            history = [{"role": "assistant", "content": "word " * 1000}
                       for _ in range(370)]     # ~1,250 tokens each
            watch._state = None
            result = watch._on_pre_llm_call(
                session_id="heavy", platform="desktop", conversation_history=history)
            check_true("heavy session fires", result is not None)
            notice = (result or {}).get("context", "")
            check_true("notice says it is a runtime measurement",
                       "not a user message" in notice)
            check_true("notice names the skill", "long-session-handoff" in notice)
            check_true("notice reports tokens and the wall",
                       "tokens" in notice and "%" in notice)
            check_true("notice forbids a silent handoff",
                       "Do not hand off silently" in notice)

            # Same band -> silent.
            again = watch._on_pre_llm_call(
                session_id="heavy", platform="desktop", conversation_history=history)
            check("second call in the same band is silent", again, None)

            # Suppressed -> silent even when critical.
            state = json.loads(
                (home / "runtime" / "session-weight-watch.json").read_text(encoding="utf-8"))
            state["heavy"]["suppressed"] = True
            (home / "runtime" / "session-weight-watch.json").write_text(
                json.dumps(state), encoding="utf-8")
            watch._state = None
            check("suppressed session stays silent",
                  watch._on_pre_llm_call(session_id="heavy", platform="desktop",
                                         conversation_history=history * 2), None)
        finally:
            os.environ.pop("HERMES_HOME", None)
            watch._state = None


def test_plugin_fails_open():
    """A broken watcher must never cost a turn."""
    saved_sw, saved_tried = watch._sw, watch._sw_tried

    class Exploding:
        def __getattr__(self, name):
            raise RuntimeError("boom")

    watch._sw = Exploding()
    watch._sw_tried = True
    try:
        check("exception inside the hook returns None",
              watch._on_pre_llm_call(session_id="s", platform="desktop"), None)
    finally:
        watch._sw, watch._sw_tried = saved_sw, saved_tried

    watch._sw, watch._sw_tried = None, False
    with tmpdir() as tmp:
        os.environ["HERMES_HOME"] = str(tmp)
        try:
            check("missing scorer returns None, quietly",
                  watch._on_pre_llm_call(session_id="s", platform="desktop"), None)
        finally:
            os.environ.pop("HERMES_HOME", None)
            watch._sw, watch._sw_tried = saved_sw, saved_tried


def test_plugin_registers_the_documented_hook():
    registered = []

    class Ctx:
        def register_hook(self, name, fn):
            registered.append((name, fn))

        @property
        def state(self):
            raise RuntimeError("no state facade on this build")

    watch.register(Ctx())
    check("registers exactly one hook", len(registered), 1)
    check("and it is pre_llm_call", registered[0][0], "pre_llm_call")
    check("manifest declares the same hook",
          "pre_llm_call" in (ROOT / "plugin" / "session-weight-watch"
                             / "plugin.yaml").read_text(encoding="utf-8"), True)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        try:
            fn()
        except Exception as exc:
            import traceback
            FAIL.append("%s raised %s: %s\n%s" % (
                fn.__name__, type(exc).__name__, exc, traceback.format_exc(limit=3)))
    print("handoff: %d passed, %d failed" % (len(PASS), len(FAIL)))
    for line in PASS:
        print("  ok    %s" % line)
    for line in FAIL:
        print("  FAIL  %s" % line)
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
