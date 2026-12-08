#!/usr/bin/env python3
"""Export a parent Hermes session to disk so a continuation can READ IT ALL.

WHY THIS EXISTS
---------------
A handoff brief is a summary written by the agent that is handing off, so it
inherits that agent's blind spots -- and those blind spots are exactly what made
the session run long. The continuation has to read the parent transcript itself.

Hand-written sqlite in the continuation chat failed twice in practice: once it
was skipped entirely (the seeding prompt named only the brief), and once it
dropped ``role='tool'`` and with it every measurement that was never restated in
prose. This script removes both failure modes: one command, everything on disk,
counts printed so the read can be VERIFIED rather than claimed.

USAGE
    python dump_parent_session.py <session_id> [out_dir] [--profile NAME]
                                  [--no-dropped] [--quiet]

    out_dir defaults to  <hermes home>/handoffs/<session_id>/

WHAT IT WRITES
    01-user-messages.md    every user message, verbatim, in order, deduped.
                           The standing instructions, the rejections, the
                           repeated asks.
    02-decisions.md        assistant messages over 400 chars: decisions and
                           measurements.
    03-full-transcript.txt everything, tool calls and results included, tool
                           payloads clipped per row (full length noted).
    04-index.json          counts, duplicate groups, tool census, time span,
                           and the token/weight numbers at export time.
    05-dropped-context.md  ONLY when the session was compacted: the turns
                           Hermes summarised away, recovered from disk.

Read them in that order. 01 is the one that must be read completely.

THE HERMES-SPECIFIC PART
------------------------
Hermes compacts a session IN PLACE. Replaced turns are not deleted -- they stay
in ``state.db`` with ``active = 0, compacted = 1``. So a compacted session still
holds its own lost history, and file 05 is that history, restored. Measured on
real sessions: 1,219 archived rows / 1.5 MB in one, 2,557 rows / 2.2 MB in
another. Nothing else recovers those turns, which is why they get their own file
instead of being mixed into the transcript.

Files 01 and 02 cover the LIVE conversation by default (what the model can still
see) and mark anything that came from the archive, so the continuation can tell
"the user said this" from "the user said this before it was compacted away".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

TOOL_CLIP = 600          # chars of each tool result kept inline in 03
DROPPED_CLIP = 400       # chars of each archived tool result kept inline in 05
DECISION_MIN = 400       # an assistant message shorter than this is chatter


def hermes_home(profile=None):
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        base = Path(env)
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = (Path(local) if local else Path.home() / "AppData" / "Local") / "hermes"
    else:
        base = Path.home() / ".hermes"
    return base / "profiles" / profile if profile else base


def db_uri(path):
    """Read-only URI. ``as_uri()`` percent-encodes -- see session_weight.db_uri."""
    return Path(path).as_uri() + "?mode=ro"


def ts(value):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(value)))
    except (TypeError, ValueError):
        return "?"


def flatten_calls(raw):
    """``tool_calls`` is a JSON list; render one line per call."""
    if not raw:
        return ""
    try:
        calls = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return "  >> <unparseable tool_calls: %s>" % str(raw)[:120]
    out = []
    for call in calls or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") or {}
        name = fn.get("name")
        args = fn.get("arguments") or ""
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        args = " ".join(args.split())
        if len(args) > 500:
            args = args[:500] + "... (+%d chars)" % (len(args) - 500)
        out.append("  >> %s(%s)" % (name, args))
    return "\n".join(out)


def write_text(path, text, quiet=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if not quiet:
        print("%s  %s chars" % (path, "{:,}".format(len(text))))


def main(argv=None):
    # Windows consoles default to a legacy code page, and every session title in
    # a non-English workflow then crashes the final print with UnicodeEncodeError
    # -- after the files were already written, which reads as total failure.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(
        prog="dump_parent_session.py",
        description="Export a parent Hermes session so a continuation can read it in full.",
    )
    parser.add_argument("session_id", nargs="?", help="parent session id")
    parser.add_argument("out_dir", nargs="?", default=None,
                        help="output directory (default: <hermes home>/handoffs/<id>)")
    # An earlier version parsed argv by position after stripping --flags, so
    # `dump.py <id> --profile default` silently used "default" as the OUTPUT
    # DIRECTORY and created a folder called ./default. argparse removes the
    # whole class of bug.
    parser.add_argument("--profile", default=None, help="read another Hermes profile's store")
    parser.add_argument("--db", default=None, help="explicit state.db path (testing)")
    parser.add_argument("--no-dropped", action="store_true",
                        help="skip 05-dropped-context.md even if the session was compacted")
    parser.add_argument("--quiet", "-q", action="store_true", help="only print the summary counts")
    args = parser.parse_args(argv)

    if not args.session_id:
        parser.print_help()
        return 2

    db = Path(args.db) if args.db else hermes_home(args.profile) / "state.db"
    if not db.exists():
        print("state.db not found: %s" % db)
        print("Set HERMES_HOME, or pass --profile <name> for a profile store.")
        return 1

    try:
        con = sqlite3.connect(db_uri(db), uri=True, timeout=10)
    except sqlite3.Error as exc:
        print("cannot open %s: %s" % (db, exc))
        return 1
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    sid = args.session_id
    meta = cur.execute(
        "SELECT id, title, display_name, message_count, tool_call_count, "
        "api_call_count, input_tokens, started_at, last_activity_at, model, "
        "model_config, git_branch, cwd, source, parent_session_id, end_reason "
        "FROM sessions WHERE id = ?", (sid,)
    ).fetchone()
    if meta is None:
        print("no such session: %s" % sid)
        print("recent sessions:")
        for row in cur.execute(
            "SELECT id, title, message_count FROM sessions "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 10"
        ):
            print("    %-26s %6s  %s" % (row["id"], row["message_count"] or 0,
                                         (row["title"] or "")[:50]))
        return 1

    out_dir = Path(args.out_dir) if args.out_dir else (
        hermes_home(args.profile) / "handoffs" / sid)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = cur.execute(
        "SELECT id, role, content, tool_calls, tool_name, timestamp, active, "
        "compacted FROM messages WHERE session_id = ? ORDER BY id ASC", (sid,)
    ).fetchall()

    live = [r for r in rows if r["active"] == 1]
    archived = [r for r in rows if r["active"] != 1]
    dropped = [r for r in archived if r["compacted"] == 1]

    counts = {}
    tools = {}
    for r in live:
        counts[r["role"]] = counts.get(r["role"], 0) + 1
        if r["tool_name"]:
            tools[r["tool_name"]] = tools.get(r["tool_name"], 0) + 1

    title = meta["title"] or meta["display_name"] or sid

    # ---- 01 user messages: live first, then anything only in the archive ----
    # An interrupted turn in the desktop app re-emits earlier messages under new
    # ids, so the tail of a long session repeats itself (measured: 61 user rows
    # were 26 distinct messages, each appearing up to three times). Dedupe by
    # exact content; 03 keeps every row so nothing is destroyed.
    seen = set()
    dupes = 0
    user_parts = [
        "# %s -- every user message\n" % title,
        "session `%s` - %d live user rows - %s -> %s\n" % (
            sid, counts.get("user", 0), ts(meta["started_at"]), ts(meta["last_activity_at"])),
        "Read ALL of this. Look for: every 'no' and why, instructions repeated\n"
        "more than once, judgements on specific artefacts, and asks that were\n"
        "never completed.\n",
    ]
    for r in live:
        if r["role"] != "user" or not r["content"]:
            continue
        key = hashlib.sha1(r["content"].strip().encode("utf-8")).hexdigest()
        if key in seen:
            dupes += 1
            continue
        seen.add(key)
        user_parts.append("\n## [%s] %s\n\n%s\n" % (r["id"], ts(r["timestamp"]), r["content"]))

    archived_only_users = 0
    archive_block = []
    for r in dropped:
        if r["role"] != "user" or not r["content"]:
            continue
        key = hashlib.sha1(r["content"].strip().encode("utf-8")).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        archived_only_users += 1
        archive_block.append("\n## [%s] %s  (compacted away -- recovered from disk)\n\n%s\n"
                             % (r["id"], ts(r["timestamp"]), r["content"]))
    if archive_block:
        user_parts.append(
            "\n\n---\n\n## Messages the model can no longer see\n\n"
            "Hermes compacted these turns out of the live context. They were\n"
            "recovered from `state.db` (active=0, compacted=1). They are still\n"
            "the user's own words and still binding.\n")
        user_parts.extend(archive_block)

    # ---- 02 assistant decisions ----
    seen_a = set()
    dupes_a = 0
    dec_parts = [
        "# %s -- assistant decisions and measurements\n" % title,
        "Messages over %d chars only; tool chatter lives in 03.\n" % DECISION_MIN,
    ]
    for r in live:
        content = r["content"]
        if r["role"] != "assistant" or not content or len(content) < DECISION_MIN:
            continue
        key = hashlib.sha1(content.strip().encode("utf-8")).hexdigest()
        if key in seen_a:
            dupes_a += 1
            continue
        seen_a.add(key)
        dec_parts.append("\n## [%s] %s\n\n%s\n" % (r["id"], ts(r["timestamp"]), content))

    # ---- 03 full transcript, nothing dropped ----
    full = ["# %s -- FULL live transcript (%d rows)\n" % (title, len(live))]
    for r in live:
        if r["role"] == "user":
            full.append("\n===== [%s] USER %s =====\n%s" % (r["id"], ts(r["timestamp"]),
                                                            r["content"] or ""))
        elif r["role"] == "assistant":
            seg = "\n----- [%s] ASSISTANT %s -----" % (r["id"], ts(r["timestamp"]))
            if r["content"] and r["content"].strip():
                seg += "\n" + r["content"]
            calls = flatten_calls(r["tool_calls"])
            if calls:
                seg += "\n" + calls
            full.append(seg)
        else:
            body = " ".join((r["content"] or "").split())
            extra = ""
            if len(body) > TOOL_CLIP:
                extra = "... (+%d chars)" % (len(body) - TOOL_CLIP)
                body = body[:TOOL_CLIP]
            full.append("  << [%s] %s%s" % (r["tool_name"], body, extra))

    files = {
        "01-user-messages.md": "\n".join(user_parts),
        "02-decisions.md": "\n".join(dec_parts),
        "03-full-transcript.txt": "\n".join(full),
    }

    # ---- 05 dropped context: what compaction took out of the live set ----
    dropped_written = 0
    if dropped and not args.no_dropped:
        d_parts = [
            "# %s -- context Hermes compacted away\n" % title,
            "%d rows, recovered from `state.db` (active=0, compacted=1).\n" % len(dropped),
            "These turns are no longer sent to the model. They are not lost:\n"
            "Hermes archives rather than deletes, so this file is the history\n"
            "that a summary replaced. Read it when the brief or the live\n"
            "transcript references something you cannot find.\n",
        ]
        for r in dropped:
            when = ts(r["timestamp"])
            if r["role"] == "user":
                d_parts.append("\n===== [%s] USER %s =====\n%s" % (r["id"], when, r["content"] or ""))
            elif r["role"] == "assistant":
                seg = "\n----- [%s] ASSISTANT %s -----" % (r["id"], when)
                if r["content"] and r["content"].strip():
                    seg += "\n" + r["content"]
                calls = flatten_calls(r["tool_calls"])
                if calls:
                    seg += "\n" + calls
                d_parts.append(seg)
            else:
                body = " ".join((r["content"] or "").split())
                extra = ""
                if len(body) > DROPPED_CLIP:
                    extra = "... (+%d chars)" % (len(body) - DROPPED_CLIP)
                    body = body[:DROPPED_CLIP]
                d_parts.append("  << [%s] %s%s" % (r["tool_name"], body, extra))
        files["05-dropped-context.md"] = "\n".join(d_parts)
        dropped_written = len(dropped)

    # ---- 04 index: the numbers the continuation must quote back ----
    weight = {}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import session_weight as sw  # noqa: E402

        wcon = sw.connect(profile=args.profile, path=str(db))
        if wcon is not None:
            sig = sw.measure(wcon, sid, profile=args.profile)
            tier, reasons, urgency = sw.score(sig)
            weight = {
                "tokens_estimated": sig.get("tokens"),
                "token_source": sig.get("token_source"),
                "wall": sig.get("wall"),
                "wall_kind": sig.get("wall_kind"),
                "pct_of_wall": round(sig.get("pct_of_wall") or 0.0, 4),
                "active_hours": round(sig.get("active_hours") or 0.0, 2),
                "span_hours": round(sig.get("span_hours") or 0.0, 2),
                "tier": tier,
                "reasons": reasons,
                "urgency": urgency,
            }
            wcon.close()
    except Exception as exc:      # never fail the export over the extra numbers
        weight = {"error": "%s: %s" % (type(exc).__name__, exc)}

    mc = {}
    if meta["model_config"]:
        try:
            parsed = json.loads(meta["model_config"])
            if isinstance(parsed, dict):
                mc = parsed
        except (TypeError, ValueError):
            mc = {}

    index = {
        "session_id": sid,
        "title": meta["title"],
        "model": meta["model"],
        "provider": mc.get("provider", ""),
        "base_url": mc.get("base_url", ""),
        "max_iterations": mc.get("max_iterations"),
        "source": meta["source"],
        "cwd": meta["cwd"],
        "git_branch": meta["git_branch"],
        "parent_session_id": meta["parent_session_id"],
        "end_reason": meta["end_reason"],
        "rows_live": len(live),
        "rows_archived": len(archived),
        "rows_compacted_away": len(dropped),
        "rows_total": len(rows),
        "rows_by_role_live": counts,
        "tool_census_live": dict(sorted(tools.items(), key=lambda kv: -kv[1])),
        "user_unique": len(seen) - archived_only_users,
        "user_unique_including_archive": len(seen),
        "user_duplicates_collapsed": dupes,
        "user_recovered_from_archive": archived_only_users,
        "assistant_long_unique": len(seen_a),
        "assistant_duplicates_collapsed": dupes_a,
        "api_calls": meta["api_call_count"],
        "input_tokens_cumulative": meta["input_tokens"],
        "started": ts(meta["started_at"]),
        "last_activity": ts(meta["last_activity_at"]),
        "weight_at_export": weight,
        "exported_at": ts(time.time()),
        "out_dir": str(out_dir),
        "hermes_home": str(hermes_home(args.profile)),
        "profile": args.profile or "default",
    }
    files["04-index.json"] = json.dumps(index, ensure_ascii=False, indent=2)

    for name in ("01-user-messages.md", "02-decisions.md", "03-full-transcript.txt",
                 "04-index.json", "05-dropped-context.md"):
        if name in files:
            write_text(out_dir / name, files[name], quiet=args.quiet)

    print()
    print("live rows %d = %s" % (
        len(live), " + ".join("%s %d" % (k, v) for k, v in sorted(counts.items()))))
    print("unique user messages %d (collapsed %d duplicates)" % (
        len(seen) - archived_only_users, dupes))
    print("long assistant messages %d (collapsed %d)" % (len(seen_a), dupes_a))
    if archived:
        print("archived on disk %d rows%s" % (
            len(archived),
            " -- %d recovered into 05-dropped-context.md" % dropped_written
            if dropped_written else " (none from compaction)"))
    if archived_only_users:
        print("NOTE: %d user message(s) exist ONLY in the archive; they are in 01 "
              "under 'Messages the model can no longer see'." % archived_only_users)
    if weight.get("pct_of_wall") is not None and not weight.get("error"):
        print("weight at export: %s tokens, %.0f%% of the %s wall" % (
            "{:,}".format(weight.get("tokens_estimated") or 0),
            (weight.get("pct_of_wall") or 0) * 100,
            "{:,}".format(weight.get("wall") or 0)))
    print()
    print("READ 01-user-messages.md IN FULL before doing anything else.")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
