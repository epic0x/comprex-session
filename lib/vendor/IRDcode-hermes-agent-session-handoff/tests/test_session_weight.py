#!/usr/bin/env python3
"""Tests for session_weight.py -- the arithmetic, the gate, and the three traps.

    python tests/test_session_weight.py

No pytest, no network, no Hermes install required: every test builds a throwaway
state.db with the real schema columns and asserts against it. Run it before
opening a PR, and run it on your own machine if a number here looks wrong for
your setup.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skill" / "long-session-handoff" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPTS / (name + ".py")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sw = load("session_weight")

PASS, FAIL = [], []


class tmpdir:
    """TemporaryDirectory that tolerates a still-open sqlite handle.

    On Windows an open handle makes rmtree raise, and a cleanup failure would
    otherwise be reported as a test failure. The tests here deliberately leave
    one connection open (that is the failure mode being asserted), so cleanup is
    best-effort.
    """

    def __enter__(self):
        self.path = tempfile.mkdtemp()
        return self.path

    def __exit__(self, *exc):
        import shutil
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def check(label, got, want):
    if got == want:
        PASS.append(label)
    else:
        FAIL.append("%s\n    got  %r\n    want %r" % (label, got, want))


def check_true(label, got):
    check(label, bool(got), True)


# --------------------------------------------------------------- fixtures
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
"""


def make_db(path, rows, *, sid="s1", model="test/model", api_calls=0,
            input_tokens=0, prompt=None, mc=None):
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    phash = None
    if prompt:
        phash = "h1"
        con.execute("INSERT INTO system_prompts VALUES (?,?)", (phash, prompt))
    con.execute(
        "INSERT INTO sessions (id, source, title, model, model_config, message_count,"
        " tool_call_count, api_call_count, input_tokens, started_at, last_activity_at,"
        " system_prompt_hash, archived, hidden) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,0)",
        (sid, "desktop", "Test session", model, json.dumps(mc or {}), len(rows),
         3, api_calls, input_tokens, 1000.0, 2000.0, phash))
    for row in rows:
        con.execute(
            "INSERT INTO messages (session_id, role, content, tool_calls, tool_name,"
            " reasoning_content, timestamp, active, compacted)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (sid, row.get("role", "user"), row.get("content", ""),
             row.get("tool_calls"), row.get("tool_name"), row.get("reasoning_content"),
             row.get("timestamp", 1000.0), row.get("active", 1), row.get("compacted", 0)))
    con.commit()
    con.close()


# ------------------------------------------------------- compaction arithmetic
def test_threshold_arithmetic():
    # Verified live against Hermes' own log: window 1,000,000, threshold 0.50 ->
    # 500,000, and Hermes logged "~501,079 tokens >= 500,000 threshold".
    check("1M window compacts at 500,000",
          sw.compaction_threshold(1_000_000, sw.effective_threshold_pct(1_000_000, 0.50)),
          500_000)
    # Windows under 512,000 get a 75% floor, so a 200k window compacts at 150k,
    # not at the configured 50%.
    check("200k window is floored to 75%",
          sw.effective_threshold_pct(200_000, 0.50), 0.75)
    check("200k window compacts at 150,000",
          sw.compaction_threshold(200_000, sw.effective_threshold_pct(200_000, 0.50)),
          150_000)
    # A 64k window would otherwise get max(0.75*64000, 64000) == the whole window,
    # which can never be reached; Hermes falls back to 85%.
    check("64k window degenerate case -> 85%",
          sw.compaction_threshold(64_000, sw.effective_threshold_pct(64_000, 0.50)),
          54_400)
    # An explicitly higher threshold is respected (raise-only floor).
    check("explicit 0.85 on a small window is kept",
          sw.effective_threshold_pct(200_000, 0.85), 0.85)
    # max_tokens is reserved out of the same window.
    check("max_tokens shrinks the input budget",
          sw.compaction_threshold(1_000_000, 0.50, 100_000), 450_000)


def test_wall_kinds():
    with tmpdir() as tmp:
        home = Path(tmp)
        (home / "context_length_cache.yaml").write_text(
            "context_lengths:\n  test/model@: 1000000\n", encoding="utf-8")
        (home / "config.yaml").write_text(
            "compression:\n  enabled: true\n  threshold: 0.5\n", encoding="utf-8")
        os.environ["HERMES_HOME"] = str(home)
        try:
            wall, kind, detail = sw.resolve_wall("test/model")
            check("compaction wall from config", (wall, kind), (500_000, "compact"))
            check("window came from the cache, not a guess",
                  detail["window_source"], "context_length_cache.yaml")

            (home / "config.yaml").write_text(
                "compression:\n  enabled: false\n", encoding="utf-8")
            wall, kind, _ = sw.resolve_wall("test/model")
            check("compression off -> provider wall", (wall, kind), (1_000_000, "provider"))

            (home / "config.yaml").write_text(
                "compression:\n  enabled: true\n  threshold: 0.5\n"
                "  threshold_tokens: 120000\n", encoding="utf-8")
            wall, kind, detail = sw.resolve_wall("test/model")
            check("threshold_tokens caps the wall", wall, 120_000)
            check("and says so", detail.get("floored_by"), "compression.threshold_tokens")

            # A threshold written as 50 instead of 0.50 must not become 50x.
            (home / "config.yaml").write_text(
                "compression:\n  enabled: true\n  threshold: 50\n", encoding="utf-8")
            wall, _, _ = sw.resolve_wall("test/model")
            check("threshold 50 is read as 50%", wall, 500_000)
        finally:
            os.environ.pop("HERMES_HOME", None)


# ------------------------------------------------------------------ the traps
def test_trap_live_vs_archived_rows():
    """Trap 1: archived rows are history, not context.

    Hermes compacts in place and keeps the replaced turns (active=0,
    compacted=1). Measured on real sessions the total ran 2-4x the live set, and
    scoring the total is what fired handoffs on sessions at 32% of their limit.
    """
    with tmpdir() as tmp:
        db = Path(tmp) / "state.db"
        rows = ([{"role": "user", "content": "x" * 400, "active": 0, "compacted": 1}] * 900
                + [{"role": "user", "content": "y" * 400, "active": 1}] * 100)
        make_db(db, rows)
        con = sw.connect(path=str(db))
        sig = sw.measure(con, "s1")
        check("live rows counted", sig["live_rows"], 100)
        check("archived rows counted separately", sig["archived_rows"], 900)
        check("total is live+archived", sig["total_rows"], 1000)
        # 100 live rows of 400 chars is ~110 tokens each: nowhere near a wall.
        check_true("archived rows do not inflate the token count",
                   sig["tokens"] < 20_000)
        con.close()


def test_trap_active_vs_span_time():
    """Trap 2: elapsed time is not working time.

    Measured: one session reported a 15.98h span of which a single gap was 14.43h
    of the chat asleep -- 1.55h of actual work.
    """
    with tmpdir() as tmp:
        db = Path(tmp) / "state.db"
        base = 1_000_000.0
        stamps = [base + i * 60 for i in range(30)]          # 29 min of work
        stamps.append(stamps[-1] + 14.43 * 3600)             # overnight gap
        stamps += [stamps[-1] + i * 60 for i in range(1, 31)]  # 30 more min
        rows = [{"role": "user", "content": "hi", "timestamp": t} for t in stamps]
        make_db(db, rows)
        con = sw.connect(path=str(db))
        sig = sw.measure(con, "s1")
        check_true("span includes the idle gap (>15h)", sig["span_hours"] > 15)
        check_true("active time excludes it (<1.1h)", sig["active_hours"] < 1.1)
        check_true("active time is not zero either", sig["active_hours"] > 0.9)
        con.close()


def test_trap_marker_in_tool_output():
    """Trap 3: a marker the agent READ is not a compaction that happened.

    Measured: 35 tool rows in a real database contain "[CONTEXT COMPACTION"
    purely because a session read a file quoting it, and one session scored 3
    compactions having never been compacted.
    """
    with tmpdir() as tmp:
        db = Path(tmp) / "state.db"
        rows = [
            {"role": "tool", "tool_name": "read_file",
             "content": "file says: [CONTEXT COMPACTION -- REFERENCE ONLY] ..."},
            {"role": "tool", "tool_name": "read_file",
             "content": "another dump quoting [CONTEXT COMPACTION ..."},
            {"role": "assistant", "content": "I read a file that mentions "
                                             "[CONTEXT COMPACTION in the middle."},
        ]
        make_db(db, rows)
        con = sw.connect(path=str(db))
        sig = sw.measure(con, "s1")
        check("tool output does not score as a compaction", sig["compactions"], 0)
        check("and no archived rows means never compacted",
              sig["has_been_compacted"], False)
        con.close()

    with tmpdir() as tmp:
        db = Path(tmp) / "state.db"
        rows = [
            {"role": "user", "content": "old turn", "active": 0, "compacted": 1},
            {"role": "user", "content": "[CONTEXT COMPACTION -- REFERENCE ONLY] summary",
             "active": 0, "compacted": 1},
            {"role": "user", "content": "[CONTEXT COMPACTION -- REFERENCE ONLY] summary 2"},
        ]
        make_db(db, rows)
        con = sw.connect(path=str(db))
        sig = sw.measure(con, "s1")
        check("real summary rows are counted (anchored, non-tool)", sig["compactions"], 2)
        check("archived rows prove it was compacted", sig["has_been_compacted"], True)
        con.close()


# -------------------------------------------------------------------- the gate
def _sig(pct, **kw):
    base = {"pct_of_wall": pct, "live_rows": 0, "tool_calls": 0, "active_hours": 0.0}
    base.update(kw)
    return base


def test_gate():
    tier, reasons, _ = sw.score(_sig(0.32, live_rows=1685, active_hours=5.2, tool_calls=400))
    check("32% of the wall never fires, whatever else tripped", tier, 0)
    check_true("but the crossed signals are still reported", len(reasons) >= 3)

    tier, _, _ = sw.score(_sig(0.63, live_rows=500, active_hours=4.5))
    check("63% + 2 proxies = 3 signals -> offer", tier, 1)

    tier, _, _ = sw.score(_sig(0.63))
    check("63% alone is one signal -> stay", tier, 0)

    tier, _, _ = sw.score(_sig(0.86))
    check("86% alone fires regardless of proxies", tier, 2)

    tier, _, urgency = sw.score(_sig(0.96))
    check("96% is critical", (tier, urgency), (2, "critical"))

    tier, _, _ = sw.score(_sig(0.61, live_rows=9999, tool_calls=9999, active_hours=99))
    check("one point below the gate still refuses", tier, 0)


# ------------------------------------------------- provider-anchored tokens
def test_provider_anchor():
    """The estimate is ~28% low on its own; the provider's own count fixes it.

    Measured live: 297,239 reported prompt tokens against a 214,715 chars/4
    estimate of the same live set (0.72x). The gap is tool schemas, which are in
    neither the database nor the message list.
    """
    sig = {"tokens": 214_715, "wall": 500_000, "api_calls": 106,
           "input_tokens_total": 22_942_691, "pct_of_wall": 214_715 / 500_000}
    prev = {"api_calls": 105, "input_tokens": 22_645_452, "overhead": 0}
    sample = sw.apply_observation(sig, prev)
    check("one call's delta is the provider's prompt size",
          sig["observed_prompt_tokens"], 297_239)
    check("tokens become the observed value", sig["tokens"], 297_239)
    check("overhead is learned", sample["overhead"], 297_239 - 214_715)
    check_true("pct is recomputed", abs(sig["pct_of_wall"] - 297_239 / 500_000) < 1e-9)

    # A later turn with no new API call carries the learned overhead forward.
    sig2 = {"tokens": 220_000, "wall": 500_000, "api_calls": 106,
            "input_tokens_total": 22_942_691, "pct_of_wall": 0.44}
    sw.apply_observation(sig2, sample)
    check("overhead carries to turns with no delta",
          sig2["tokens"], 220_000 + sample["overhead"])

    # Nonsense from a provider must not poison anything.
    sig3 = {"tokens": 1000, "wall": 500_000, "api_calls": 2,
            "input_tokens_total": 10**9 * 50, "pct_of_wall": 0.002}
    sw.apply_observation(sig3, {"api_calls": 1, "input_tokens": 0, "overhead": 0})
    check_true("absurd provider numbers are rejected",
               sig3.get("observed_prompt_tokens") in (None,) or sig3["tokens"] < 10**7)


# ------------------------------------------------------------------ plumbing
def test_db_uri_encodes():
    """A hand-built file: URI truncates at '#' and sqlite then creates an empty db."""
    with tmpdir() as tmp:
        nasty = Path(tmp) / "hh probe#1"
        nasty.mkdir()
        db = nasty / "state.db"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE t (x)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
        con.close()

        ok = False
        try:
            probe = sqlite3.connect(sw.db_uri(db), uri=True)
            ok = probe.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
            probe.close()
        except sqlite3.Error:
            ok = False
        check_true("as_uri() survives '#' and spaces in the path", ok)

        broken = False
        try:
            probe = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
            probe.execute("SELECT COUNT(*) FROM t").fetchone()
            probe.close()
        except sqlite3.Error:
            broken = True
        check_true("the naive URI really does fail (regression guard)", broken)


def test_missing_things_fail_soft():
    check("no such session returns ok=False",
          sw.measure(None, "nope")["ok"], False)
    with tmpdir() as tmp:
        os.environ["HERMES_HOME"] = tmp
        try:
            check("absent state.db returns None, not an exception",
                  sw.connect(), None)
        finally:
            os.environ.pop("HERMES_HOME", None)

    with tmpdir() as tmp:
        db = Path(tmp) / "state.db"
        make_db(db, [{"role": "user", "content": "hi"}])
        con = sw.connect(path=str(db))
        sig = sw.measure(con, "does-not-exist")
        check("unknown id inside a real db is ok=False", sig["ok"], False)
        con.close()


def test_config_parser_without_pyyaml():
    """The YAML fallback must read the keys this tool needs.

    A bare system Python has no PyYAML, and that is exactly the interpreter a
    plain `python session_weight.py` tends to get.
    """
    real = sys.modules.get("yaml")
    sys.modules["yaml"] = None       # force the ImportError path
    try:
        with tmpdir() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(
                "# a comment\n"
                "model:\n"
                "  default: some/model\n"
                "  context_length: 300000\n"
                "compression:\n"
                "  enabled: false\n"
                "  threshold: 0.75\n"
                "plugins:\n"
                "  enabled:\n"
                "    - session-weight-watch\n",
                encoding="utf-8")
            data = sw._yaml_load(str(path))
            check("nested scalar read without PyYAML",
                  sw._dig(data, "compression", "threshold"), 0.75)
            check("booleans coerced", sw._dig(data, "compression", "enabled"), False)
            check("ints coerced", sw._dig(data, "model", "context_length"), 300000)
            check("missing key -> default",
                  sw._dig(data, "nope", "nada", default="d"), "d")
    finally:
        if real is not None:
            sys.modules["yaml"] = real
        else:
            sys.modules.pop("yaml", None)


def test_end_to_end_report():
    """A realistic session produces a coherent verdict and a printable report."""
    with tmpdir() as tmp:
        home = Path(tmp)
        (home / "context_length_cache.yaml").write_text(
            "context_lengths:\n  test/model@: 200000\n", encoding="utf-8")
        (home / "config.yaml").write_text(
            "compression:\n  enabled: true\n  threshold: 0.5\n", encoding="utf-8")
        db = home / "state.db"
        # 150,000-token wall; build ~140,000 tokens of live content.
        chunk = "word " * 1000            # ~1,250 tokens per row
        rows = [{"role": "assistant", "content": chunk,
                 "timestamp": 1_000_000 + i * 30} for i in range(112)]
        make_db(db, rows, model="test/model", prompt="system " * 500)
        os.environ["HERMES_HOME"] = str(home)
        try:
            con = sw.connect()
            sig = sw.measure(con, "s1")
            tier, reasons, urgency = sw.score(sig)
            check("wall resolved from the cache", sig["wall"], 150_000)
            check_true("context is measured near the wall",
                       0.85 <= sig["pct_of_wall"] <= 1.05)
            check("verdict is act-now", tier, 2)
            con.close()

            # cmd_explain prints a full report; capture it so the suite's own
            # output stays readable and the exit code is still asserted.
            import io as _io
            from contextlib import redirect_stdout as _redirect
            buf = _io.StringIO()
            with _redirect(buf):
                out = sw.cmd_explain(None, "s1")
            check("explain exits clean", out, 0)
            check_true("explain names the wall", "WALL" in buf.getvalue())
            check_true("explain prints a verdict", "VERDICT" in buf.getvalue())
        finally:
            os.environ.pop("HERMES_HOME", None)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        try:
            fn()
        except Exception as exc:       # a crashing test is a failing test
            import traceback
            FAIL.append("%s raised %s: %s\n%s"
                        % (fn.__name__, type(exc).__name__, exc,
                           traceback.format_exc(limit=3)))
    print("session_weight: %d passed, %d failed" % (len(PASS), len(FAIL)))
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
