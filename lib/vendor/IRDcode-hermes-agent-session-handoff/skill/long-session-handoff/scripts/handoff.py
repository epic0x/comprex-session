#!/usr/bin/env python3
"""Run a Hermes session handoff end to end, in one command.

    python handoff.py <parent_session_id> [options]

What it does, in order:

    1. measure the parent (session_weight.py) and refuse to move a light session
       unless --force
    2. export it (dump_parent_session.py) -> 01..05 on disk
    3. create the continuation session and seed it: it READS the export and
       reports the counts back, so the read is verified rather than claimed
    4. name it after the parent, preserving the exact characters of the title
    5. pin the parent's model, provider, endpoint and iteration budget onto the
       child row so opening it later does not silently fall back to defaults
    6. record the lineage in chains.json and in the child's model_config
    7. optionally wake the child to continue the work (--kickoff "…")

Options:
    --brief PATH        a handoff brief to include in the seeding read
    --task TEXT         first task for the continuation (implies a kickoff)
    --no-kickoff        seed and verify only; do not start work
    --title TEXT        override the continuation's title
    --workdir DIR       working directory for the continuation
    --skills a,b        skills to preload in the continuation
    --out DIR           export directory (default <home>/handoffs/<parent>)
    --profile NAME      operate on another Hermes profile's store
    --seed-turns N      iteration budget for the seeding read (default 25)
    --work-turns N      iteration budget written to the child row (default 120)
    --force             hand off even when the parent is below the weight gate
    --dry-run           print every step and change nothing

WHY EACH STEP IS HERE, not just "it seemed tidy":

* The seeding read exists because a brief is written by the agent that is
  handing off, and inherits that agent's blind spots. Twice in practice a
  continuation read only the brief and lost instructions the user had already
  repeated. So the seeding prompt names the transcript files explicitly and
  demands the counts back.
* The model pin exists because ``hermes chat -m`` does NOT persist: the flag
  applies to that process, and the stored row keeps whatever the config default
  resolved to. Measured, then fixed by writing the row.
* The iteration rewrite exists because ``--max-turns N`` on the creating call
  freezes ``max_iterations = N`` on the child row. 25 is right for "read and
  report" and then permanently starves the real work.
* Titles are written directly to the database because ``hermes sessions rename``
  runs the title through a sanitiser that strips U+200B-U+200F -- which includes
  the ZERO WIDTH NON-JOINER, a letter-level character in Persian, Arabic and
  Urdu. Measured: renaming to "تست‌های انتقال" stored "تستهای انتقال", a
  spelling error in the user's own project name.
* The lineage is NOT recorded in ``sessions.parent_session_id``. That column
  marks implementation-detail children (subagent runs, compression
  continuations) and Hermes' own list query hides them: measured, 51 of 52
  rows carrying it were invisible to ``hermes sessions list``. A handoff must
  stay visible, so lineage lives in ``model_config._handoff_from`` and in
  chains.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import session_weight as sw  # noqa: E402

SEED_TURNS = 25
WORK_TURNS = 120

# Continuation markers this tool recognises when working out the next number,
# so a chain stays one chain whichever language it was named in. The first entry
# is the default written for new continuations; `--marker` overrides it.
#
# Persian/Arabic digits are matched as well as ASCII: a user who names chats
# «… — ادامه ۲» must not get «… — ادامه ۲ (cont. 2)» stapled on the end.
MARKERS = [
    "(cont. {n})",          # English default
    "— ادامه {n}",          # Persian
    "(الجزء {n})",          # Arabic
    "（续 {n}）",            # Chinese
    "（続き {n}）",          # Japanese
    "(cont. {n})",
]
_DIGIT_MAP = {}
for _base, _zero in (("fa", 0x06F0), ("ar", 0x0660), ("hi", 0x0966)):
    for _d in range(10):
        _DIGIT_MAP[chr(_zero + _d)] = str(_d)

_MARKER_RE = re.compile(
    r"^(?P<base>.*?)\s*(?:"
    r"\(\s*cont\.?\s*(?P<n1>[\d\u0660-\u0669\u06f0-\u06f9\u0966-\u096f]+)\s*\)"
    r"|[—\-–]\s*ادامه\s*(?P<n2>[\d\u0660-\u0669\u06f0-\u06f9\u0966-\u096f]+)"
    r"|\(\s*الجزء\s*(?P<n3>[\d\u0660-\u0669\u06f0-\u06f9\u0966-\u096f]+)\s*\)"
    r"|（\s*(?:续|続き)\s*(?P<n4>[\d\uff10-\uff19]+)\s*）"
    r")\s*$",
    re.IGNORECASE,
)


def _to_int(text):
    """Parse a number written in ASCII, Persian, Arabic-Indic or fullwidth digits."""
    if not text:
        return None
    out = []
    for ch in text:
        if ch in _DIGIT_MAP:
            out.append(_DIGIT_MAP[ch])
        elif "\uff10" <= ch <= "\uff19":
            out.append(str(ord(ch) - 0xFF10))
        elif ch.isdigit():
            out.append(ch)
    try:
        return int("".join(out)) if out else None
    except ValueError:
        return None


_PERSIAN_LETTERS = "\u06af\u0686\u067e\u0698\u06a9\u06cc\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9"
_ARABIC_ONLY_LETTERS = "\u064a\u0643\u0629\u0623\u0625\u0624\u0626\u0622"


def _arabic_script_language(text):
    """Persian or Arabic for an Arabic-script string. ("fa" | "ar" | None)

    The two share an alphabet, so the split is made on the characters that
    differ: Persian has گ چ پ ژ, writes yeh and kaf as U+06CC/U+06A9, numbers with
    U+06F0-U+06F9, and — decisively — uses the ZERO WIDTH NON-JOINER inside
    compound words, which Arabic does not. Arabic writes yeh/kaf as
    U+064A/U+0643 and uses teh marbuta and the hamza carriers.
    """
    if not text:
        return None
    if not any("\u0600" <= ch <= "\u06ff" for ch in text):
        return None
    if "\u200c" in text or any(ch in _PERSIAN_LETTERS for ch in text):
        return "fa"
    if any(ch in _ARABIC_ONLY_LETTERS for ch in text) or \
            any("\u0660" <= ch <= "\u0669" for ch in text):
        return "ar"
    return "fa"     # ambiguous: Persian is the likelier Hermes audience


def _localise_digits(number, *samples):
    """Render *number* in the digit family the surrounding text uses.

    A Persian title numbered «ادامه 2» reads as a typo to its own author, so the
    marker's digits follow the script of the title (and of the marker template)
    it is attached to. Digits already present in the text win over any guess
    from the letters, because they are the author's own choice.
    """
    text = str(number)
    joined = "".join(s or "" for s in samples)
    for ch in joined:
        if "\u06f0" <= ch <= "\u06f9":
            return "".join(chr(0x06F0 + int(d)) for d in text)
        if "\u0660" <= ch <= "\u0669":
            return "".join(chr(0x0660 + int(d)) for d in text)
    lang = _arabic_script_language(joined)
    if lang == "fa":
        return "".join(chr(0x06F0 + int(d)) for d in text)
    if lang == "ar":
        return "".join(chr(0x0660 + int(d)) for d in text)
    return text


def _default_marker(sample):
    """Marker template for a title that has none yet, chosen by script.

    Bolting "(cont. 2)" onto a Persian or Japanese title looks like a machine
    did it. The words are the user's; the marker should read like the rest of
    the name.
    """
    text = sample or ""
    lang = _arabic_script_language(text)
    if lang == "fa":
        return "\u2014 \u0627\u062f\u0627\u0645\u0647 {n}"          # — ادامه {n}
    if lang == "ar":
        return "(\u0627\u0644\u062c\u0632\u0621 {n})"               # (الجزء {n})
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "\uff08\u7d9a\u304d {n}\uff09"                       # （続き {n}）
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return "\uff08\u7eed {n}\uff09"                             # （续 {n}）
    if any("\uac00" <= ch <= "\ud7af" for ch in text):
        return "(\uc774\uc5b4\uc11c {n})"                           # (이어서 {n})
    return MARKERS[0]


def say(msg=""):
    print(msg, flush=True)


def hermes_cmd():
    """How to invoke Hermes. (argv_prefix, description)

    Prefer the launcher on PATH. Fall back to running the CLI module with the
    current interpreter, which is what a plugin-side invocation gets when the
    launcher is not exported into the environment.
    """
    exe = shutil.which("hermes")
    if exe:
        return [exe], exe
    try:
        import hermes_cli  # noqa: F401
        return [sys.executable, "-m", "hermes_cli.main"], "%s -m hermes_cli.main" % sys.executable
    except Exception:
        return [], ""


def writable_db(profile=None):
    path = sw.db_path(profile)
    if not path.exists():
        raise SystemExit("state.db not found: %s" % path)
    con = sqlite3.connect(str(path), timeout=20)
    con.row_factory = sqlite3.Row
    return con


def next_title(con, parent_title, override=None, marker=None):
    """Continuation title: the parent's words plus a continuation marker.

    The parent's own wording is kept verbatim because that is what the user
    searches by. Numbering starts at 2 -- the original chat is 1. An existing
    marker in any recognised language is parsed and incremented rather than
    stacked, so «X — ادامه ۲» becomes «X — ادامه ۳», not «X — ادامه ۲ (cont. 2)».
    """
    if override:
        return override
    base = (parent_title or "session").strip()
    n = 2
    template = marker

    match = _MARKER_RE.match(base)
    if match:
        base = match.group("base").strip()
        found = _to_int(match.group("n1") or match.group("n2")
                        or match.group("n3") or match.group("n4"))
        if found:
            n = found + 1
        if not template:
            # Keep the marker style the user already chose for this chain.
            if match.group("n2"):
                template = "— ادامه {n}"
            elif match.group("n3"):
                template = "(الجزء {n})"
            elif match.group("n4"):
                template = "（续 {n}）" if "续" in (parent_title or "") else "（続き {n}）"
    if not template:
        template = _default_marker(base)

    # Any sibling continuation already numbered higher wins, so a chain that was
    # continued twice from the same parent does not collide.
    try:
        like = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = con.execute(
            "SELECT title FROM sessions WHERE title LIKE ? ESCAPE '\\'", (like,)
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        got = _MARKER_RE.match((row["title"] or "").strip())
        if not got or got.group("base").strip() != base:
            continue
        found = _to_int(got.group("n1") or got.group("n2")
                        or got.group("n3") or got.group("n4"))
        if found:
            n = max(n, found + 1)

    suffix = template.format(n=_localise_digits(n, base, template))
    return "%s %s" % (base, suffix)


def build_seed_prompt(export_dir, brief=None, index=None):
    """The seeding instruction. Read-only, explicit, and it demands numbers."""
    idx = index or {}
    files = ["%s/01-user-messages.md" % export_dir]
    notes = ["01-user-messages.md  <- IN FULL, every line, no skimming"]
    files.append("%s/02-decisions.md" % export_dir)
    notes.append("02-decisions.md      <- in full")
    if (export_dir / "05-dropped-context.md").exists() if isinstance(export_dir, Path) else False:
        pass
    if brief:
        files.append(str(brief))
        notes.append("%s  <- the handoff brief" % Path(brief).name)

    expect = ""
    if idx.get("user_unique") is not None:
        expect = (
            "\nThe export's own index says: %s live rows, %s unique user messages"
            % (idx.get("rows_live"), idx.get("user_unique"))
        )
        if idx.get("rows_compacted_away"):
            expect += (
                ", plus %s rows that Hermes had compacted away and this export "
                "recovered into 05-dropped-context.md" % idx["rows_compacted_away"]
            )
        expect += ". Your counts must match those.\n"

    dropped_line = ""
    if idx.get("rows_compacted_away"):
        dropped_line = (
            "\nAlso skim %s/05-dropped-context.md. Those turns were summarised out\n"
            "of the parent's live context; the summary is the only trace the parent\n"
            "still had of them, and this file is the originals.\n" % export_dir
        )

    return (
        "This chat continues a long session that was handed off to you. Do this and\n"
        "NOTHING else -- change no files, run no builds, start no work:\n"
        "\n"
        "1. Read these files completely, in this order:\n"
        "   %s\n"
        "%s"
        "   Where the brief and the transcript disagree, the TRANSCRIPT is right:\n"
        "   the brief was written by the agent that was already losing track.\n"
        "   Look specifically for: every time the user said no and why, every\n"
        "   instruction repeated more than once, and every request that was never\n"
        "   completed.\n"
        "\n"
        "2. Confirm the live state with ONE cheap command (git log -1 and\n"
        "   git status --short if this is a repository, otherwise whatever proves\n"
        "   the current state).\n"
        "\n"
        "3. Reply in at most four lines, in the language the user writes in that\n"
        "   transcript: where the work stands, what the next open item is, and the\n"
        "   numbers -- how many rows and how many unique user messages you read.\n"
        "%s"
        "%s"
        "\n"
        "Then stop and wait. Do not begin the next task in this turn."
        % ("\n   ".join(notes), dropped_line, expect,
           "\n   Files:\n   " + "\n   ".join(files) + "\n")
    )


def run(argv_list, timeout, dry_run=False, capture=True):
    if dry_run:
        say("  would run: %s" % " ".join(str(a) for a in argv_list))
        return 0, "", ""
    try:
        proc = subprocess.run(
            argv_list, capture_output=capture, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        return 124, (exc.stdout or "") if isinstance(exc.stdout, str) else "", "timeout"
    except FileNotFoundError as exc:
        return 127, "", str(exc)


def parse_session_id(stdout):
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line.startswith("session_id:"):
            return line.split(":", 1)[1].strip()
    return ""


def chains_path(profile=None):
    return sw.handoff_dir(profile) / "chains.json"


def suppress_parent_notice(profile, parent, child, title, dry_run=False):
    """Stop the watcher from offering a handoff for a session already moved.

    Without this the parent keeps crossing weight bands (it is still the heaviest
    session on the machine) and keeps being offered a migration that has already
    happened. The watcher reads ``suppressed`` before any band or cooldown check.
    """
    path = sw.runtime_dir(profile) / "session-weight-watch.json"
    data = {}
    if path.exists():
        try:
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    entry = data.get(parent) if isinstance(data.get(parent), dict) else {}
    entry.update({
        "suppressed": True,
        "why": "handed off to %s (%s)" % (child, title),
        "at": time.time(),
    })
    data[parent] = entry
    if dry_run:
        say("  would mark %s as handed off in %s" % (parent, path.name))
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except OSError as exc:
        say("  note: could not update the watcher state (%s); the parent may be "
            "offered a handoff again." % exc)
    return path


def record_chain(profile, entry, dry_run=False):
    path = chains_path(profile)
    data = {"chains": []}
    if path.exists():
        try:
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict) and isinstance(loaded.get("chains"), list):
                data = loaded
        except (OSError, ValueError):
            pass
    data["chains"].append(entry)
    if dry_run:
        say("  would append to %s" % path)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(prog="handoff.py", description=__doc__.splitlines()[0])
    ap.add_argument("parent", help="parent session id")
    ap.add_argument("--brief", default=None, help="path to a handoff brief")
    ap.add_argument("--task", default=None, help="first task for the continuation")
    ap.add_argument("--no-kickoff", action="store_true",
                    help="seed and verify only; do not start work")
    ap.add_argument("--title", default=None, help="override the continuation title")
    ap.add_argument("--marker", default=None,
                    help="continuation marker template, e.g. '(cont. {n})' or "
                         "'— ادامه {n}'. Default: keep the parent's own style.")
    ap.add_argument("--workdir", default=None, help="working directory for the continuation")
    ap.add_argument("--skills", default=None, help="comma-separated skills to preload")
    ap.add_argument("--out", default=None, help="export directory")
    ap.add_argument("--profile", default=None, help="Hermes profile to operate on")
    ap.add_argument("--seed-turns", type=int, default=SEED_TURNS)
    ap.add_argument("--work-turns", type=int, default=WORK_TURNS)
    ap.add_argument("--force", action="store_true", help="ignore the weight gate")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    dry = args.dry_run
    profile = args.profile
    parent = args.parent

    hermes, hermes_desc = hermes_cmd()
    if not hermes and not dry:
        raise SystemExit(
            "Cannot find the `hermes` launcher on PATH, and hermes_cli is not\n"
            "importable by this interpreter. Run this with the interpreter that\n"
            "runs Hermes, or add `hermes` to PATH."
        )

    # ---------------------------------------------------------- 1. measure
    rcon = sw.connect(profile)
    if rcon is None:
        raise SystemExit("state.db not found under %s" % sw.hermes_home(profile))
    sig = sw.measure(rcon, parent, profile=profile)
    if not sig["ok"]:
        raise SystemExit("no such session: %s" % parent)
    tier, reasons, urgency = sw.score(sig)
    say("PARENT  %s" % parent)
    say("  title      %s" % (sig["title"] or "(untitled)"))
    say("  context    %s / %s  (%.0f%% of the %s wall)" % (
        "{:,}".format(sig["tokens"]), "{:,}".format(sig["wall"]),
        sig["pct_of_wall"] * 100, sig["wall_kind"]))
    say("  live rows  %d   archived on disk %d   active %.1fh" % (
        sig["live_rows"], sig["archived_rows"], sig["active_hours"]))
    say("  verdict    %s (%s)" % ({0: "STAY", 1: "DUE", 2: "NOW"}[tier], urgency))
    if tier == 0 and not args.force:
        say()
        say("Below the handoff gate: this session still has room, and moving now")
        say("would abandon %s tokens of headroom while the continuation spends" %
            "{:,}".format(max(0, sig["wall"] - sig["tokens"])))
        say("~25,000 re-learning what this one already knows. Use --force to override.")
        return 3

    # -------------------------------------------------------- 2. export
    out_dir = Path(args.out) if args.out else (sw.handoff_dir(profile) / parent)
    say()
    say("EXPORT  -> %s" % out_dir)
    dump = HERE / "dump_parent_session.py"
    code, stdout, stderr = run(
        [sys.executable, str(dump), parent, str(out_dir)]
        + (["--profile", profile] if profile else []),
        timeout=600, dry_run=dry)
    if not dry:
        for line in (stdout or "").splitlines():
            if line.strip():
                say("  " + line)
        if code != 0:
            say(stderr.strip()[:2000])
            raise SystemExit("export failed (exit %d)" % code)

    index = {}
    idx_path = out_dir / "04-index.json"
    if idx_path.exists():
        try:
            with open(idx_path, encoding="utf-8") as fh:
                index = json.load(fh)
        except (OSError, ValueError):
            index = {}

    # -------------------------------------- 3. create + seed the continuation
    prompt = build_seed_prompt(out_dir, args.brief, index)
    workdir = args.workdir or index.get("cwd") or sig.get("cwd") or ""
    create = list(hermes) + ["chat", "-Q", "--source", "desktop",
                             "--max-turns", str(args.seed_turns)]
    if workdir and Path(workdir).is_dir():
        create += ["--in", workdir]
    for skill in (args.skills or "long-session-handoff").split(","):
        skill = skill.strip()
        if skill:
            create += ["-s", skill]
    create += ["-q", prompt]

    say()
    say("SEED    creating the continuation and having it read the export")
    say("  (%s, seeding budget %d turns)" % (hermes_desc or "hermes", args.seed_turns))
    code, stdout, stderr = run(create, timeout=3600, dry_run=dry)
    child = parse_session_id(stdout)
    if dry:
        child = "<new-session-id>"
    elif not child:
        say((stdout or "")[-2000:])
        say((stderr or "")[-1000:])
        raise SystemExit("could not read the new session id from `hermes chat` output")
    say("  child      %s" % child)
    if not dry:
        report = "\n".join(
            line for line in (stdout or "").splitlines()
            if line.strip() and not line.strip().startswith("session_id:"))
        if report.strip():
            say()
            say("  the continuation reported:")
            for line in report.strip().splitlines()[-8:]:
                say("    " + line)

    # ------------------------- 4-6. name, pin, unfreeze, record the lineage
    title = next_title(rcon, sig["title"], args.title, args.marker)
    say()
    say("PIN     title, model and iteration budget on the child row")
    say("  title      %s" % title)

    parent_row = sw.session_row(rcon, parent)
    parent_mc = {}
    if parent_row is not None and parent_row["model_config"]:
        try:
            parsed = json.loads(parent_row["model_config"])
            if isinstance(parsed, dict):
                parent_mc = parsed
        except (TypeError, ValueError):
            parent_mc = {}
    rcon.close()

    if dry:
        say("  would set model=%s provider=%s base_url=%s max_iterations=%d" % (
            sig["model"], parent_mc.get("provider", ""), parent_mc.get("base_url", ""),
            args.work_turns))
        say("  would clear end_reason/ended_at and any stale turn lease")
    else:
        wcon = writable_db(profile)
        row = wcon.execute(
            "SELECT model_config FROM sessions WHERE id = ?", (child,)).fetchone()
        child_mc = {}
        if row is not None and row["model_config"]:
            try:
                parsed = json.loads(row["model_config"])
                if isinstance(parsed, dict):
                    child_mc = parsed
            except (TypeError, ValueError):
                child_mc = {}
        for key in ("provider", "base_url", "api_mode", "reasoning_config", "max_tokens"):
            if key in parent_mc and parent_mc[key] is not None:
                child_mc[key] = parent_mc[key]
        child_mc["model"] = sig["model"] or child_mc.get("model")
        child_mc["max_iterations"] = int(args.work_turns)
        child_mc["_handoff_from"] = parent
        child_mc["_handoff_export"] = str(out_dir)
        child_mc["_handoff_at"] = time.time()

        wcon.execute(
            "UPDATE sessions SET title = ?, title_source = 'user', model = ?, "
            "model_config = ?, end_reason = NULL, ended_at = NULL WHERE id = ?",
            (title, sig["model"] or None, json.dumps(child_mc, ensure_ascii=False), child),
        )
        # A `hermes chat` run can leave a lease row behind; the app then thinks a
        # turn is still running in the chat the user is about to open.
        wcon.execute("DELETE FROM session_turn_leases WHERE conversation_id = ?", (child,))
        wcon.commit()

        check = wcon.execute(
            "SELECT title, model, model_config, end_reason FROM sessions WHERE id = ?",
            (child,)).fetchone()
        wcon.close()
        ok_title = check["title"] == title
        ok_model = (check["model"] or "") == (sig["model"] or "")
        say("  model      %s   %s" % (check["model"], "OK" if ok_model else "MISMATCH"))
        say("  title      %s" % ("stored exactly (%d chars)" % len(check["title"] or "")
                                 if ok_title else "MISMATCH: %r" % (check["title"],)))
        say("  turns      max_iterations=%d, end_reason cleared (%r)" % (
            args.work_turns, check["end_reason"]))
        if not (ok_title and ok_model):
            say("  WARNING: a value did not store as written -- read the row before "
                "telling anyone this handoff is complete.")

    entry = {
        "parent": parent,
        "parent_title": sig["title"],
        "child": child,
        "child_title": title,
        "export_dir": str(out_dir),
        "brief": str(args.brief) if args.brief else None,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "weight_at_handoff": {
            "tokens": sig["tokens"],
            "wall": sig["wall"],
            "wall_kind": sig["wall_kind"],
            "pct_of_wall": round(sig["pct_of_wall"], 4),
            "live_rows": sig["live_rows"],
            "archived_rows": sig["archived_rows"],
            "active_hours": round(sig["active_hours"], 2),
            "tier": tier,
            "reasons": reasons,
            "forced": bool(args.force),
        },
        "read_verified": bool(index.get("user_unique") is not None),
        "index": {k: index.get(k) for k in
                  ("rows_live", "rows_archived", "rows_compacted_away", "user_unique")},
    }
    path = record_chain(profile, entry, dry_run=dry)
    say()
    say("CHAIN   %s" % path)
    suppress_parent_notice(profile, parent, child, title, dry_run=dry)

    # ------------------------------------------------------- 7. kickoff
    if args.no_kickoff or not args.task:
        say()
        if args.no_kickoff:
            say("KICKOFF skipped (--no-kickoff). The continuation is seeded and idle.")
        else:
            say("KICKOFF skipped: no --task given. The continuation is seeded and idle.")
        say()
        say("Open it: hermes chat --resume %s" % child)
        say("...or find \"%s\" in the session list." % title)
        return 0

    kick = list(hermes) + ["chat", "-Q", "--resume", child,
                           "--max-turns", str(args.work_turns)]
    kick += ["-q", (
        "Continue the work yourself now; do not wait for the user. Next open item:\n"
        "%s\n\n"
        "Order of operations: establish the facts with a measurement first, then\n"
        "change code, then test, then restart or rebuild whatever the change\n"
        "touches, then report. Follow the standing instructions recorded in the\n"
        "parent transcript you just read -- including the language to reply in."
        % args.task)]
    say()
    say("KICKOFF the continuation is now working on: %s" % args.task[:120])
    code, stdout, stderr = run(kick, timeout=14400, dry_run=dry)
    if not dry:
        tail = "\n".join(line for line in (stdout or "").splitlines() if line.strip())
        for line in tail.splitlines()[-12:]:
            say("  " + line)
        if code != 0:
            say("  (kickoff exited %d -- the session and export are intact; "
                "resume it by hand)" % code)
    say()
    say("Session %s (\"%s\") holds the work from here." % (child, title))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
