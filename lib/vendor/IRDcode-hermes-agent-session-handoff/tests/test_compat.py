#!/usr/bin/env python3
"""Compatibility tests: syntax floor, entry points, and other Pythons.

    python tests/test_compat.py

Three things are checked:

1. Every shipped file parses under the 3.8 grammar. The tool has to run under
   whatever Python is on the user's PATH, which is frequently older than the one
   Hermes itself bundles.
2. Every entry point answers ``--help`` and a bad-input case without a traceback,
   including on a console whose encoding cannot represent the output.
3. The whole suite is re-run under every other Python installed on this machine,
   so a version difference shows up as a failure here instead of a surprise in
   someone's terminal.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skill" / "long-session-handoff" / "scripts"
FILES = sorted(
    [p for p in (ROOT / "skill").rglob("*.py")]
    + [p for p in (ROOT / "plugin").rglob("*.py")]
    + [ROOT / "install.py"]
    + sorted((ROOT / "tests").glob("*.py"))
)
MIN_PY = (3, 8)

PASS, FAIL = [], []


def check(label, got, want):
    if got == want:
        PASS.append(label)
    else:
        FAIL.append("%s\n    got  %r\n    want %r" % (label, got, want))


def check_true(label, got):
    check(label, bool(got), True)


def test_syntax_floor():
    for path in FILES:
        source = path.read_text(encoding="utf-8")
        try:
            ast.parse(source, filename=str(path), feature_version=MIN_PY)
            PASS.append("parses under %d.%d: %s" % (MIN_PY[0], MIN_PY[1],
                                                    path.relative_to(ROOT)))
        except SyntaxError as exc:
            FAIL.append("%s does not parse under %d.%d: %s (line %s)"
                        % (path.relative_to(ROOT), MIN_PY[0], MIN_PY[1],
                           exc.msg, exc.lineno))


def test_no_hard_dependency_on_hermes():
    """The scripts must work with Hermes absent from sys.path.

    They prefer Hermes' own estimator when it is importable and fall back to a
    local mirror otherwise; a hard import would break every CLI invocation that
    runs under a system Python rather than Hermes' venv.
    """
    for name in ("session_weight.py", "dump_parent_session.py", "handoff.py"):
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        hard = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod = getattr(node, "module", None) or ""
                names = [a.name for a in node.names]
                target = mod or (names[0] if names else "")
                if not target.startswith(("agent", "hermes_", "hermes_cli", "tools.")):
                    continue
                # Guarded imports live inside a try or a function body.
                if node.col_offset == 0:
                    hard.append("%s:%d %s" % (name, node.lineno, target))
        check("no top-level Hermes import in %s" % name, hard, [])


def test_entry_points_answer_help():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    for path in (SCRIPTS / "session_weight.py", SCRIPTS / "dump_parent_session.py",
                 SCRIPTS / "handoff.py", ROOT / "install.py"):
        proc = subprocess.run([sys.executable, str(path), "--help"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120, env=env,
                              stdin=subprocess.DEVNULL)
        ok = proc.returncode in (0, 2) and "Traceback" not in (proc.stderr or "")
        check("--help works: %s" % path.name, ok, True)
        check_true("--help prints something: %s" % path.name,
                   len((proc.stdout or "") + (proc.stderr or "")) > 50)


def test_survives_a_legacy_console_encoding():
    """A Windows console defaults to a legacy code page.

    Printing a non-Latin session title there used to raise UnicodeEncodeError
    AFTER the export files were written, so a successful run looked like a total
    failure. Every entry point forces UTF-8 on its own streams; this asserts it.
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "cp1252"
    script = SCRIPTS / "dump_parent_session.py"
    proc = subprocess.run([sys.executable, str(script), "definitely-not-a-session"],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180, env=env,
                          stdin=subprocess.DEVNULL)
    check("no UnicodeEncodeError under cp1252",
          "UnicodeEncodeError" in (proc.stderr or ""), False)
    check("exits cleanly instead of crashing", proc.returncode in (0, 1), True)


def test_installer_dry_run_is_inert():
    """--dry-run must not create anything, even pointed at an empty home."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["HERMES_HOME"] = tmp
        env["PYTHONIOENCODING"] = "utf-8"
        # An empty directory has no state.db: the installer should note it and
        # still refuse to write anything in dry-run mode.
        (Path(tmp) / "skills").mkdir()
        (Path(tmp) / "plugins").mkdir()
        proc = subprocess.run([sys.executable, str(ROOT / "install.py"), "--dry-run"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=180, env=env,
                              stdin=subprocess.DEVNULL)
        check("dry run exits clean", proc.returncode, 0)
        check_true("dry run says nothing changed",
                   "nothing changed" in (proc.stdout or ""))
        leftovers = sorted(p.name for p in Path(tmp).iterdir())
        check("dry run created nothing", leftovers, ["plugins", "skills"])
        check("skills dir still empty", list((Path(tmp) / "skills").iterdir()), [])


def other_pythons():
    """Every other Python interpreter on this machine, deduplicated by version."""
    found = {}
    names = ["python3", "python", "py"]
    for minor in range(8, 20):
        names.append("python3.%d" % minor)
    for name in names:
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            proc = subprocess.run([exe, "-c", "import sys;print(sys.version.split()[0])"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        version = (proc.stdout or "").strip()
        if not version or proc.returncode != 0:
            continue
        if os.path.normcase(exe) == os.path.normcase(sys.executable):
            continue
        found.setdefault(version, exe)
    return found


def test_other_pythons():
    if os.environ.get("HANDOFF_NO_RECURSE") == "1":
        PASS.append("skipped re-running under other Pythons (already nested)")
        return
    others = other_pythons()
    if not others:
        PASS.append("no other Python interpreters found on PATH")
        return
    env = dict(os.environ)
    env["HANDOFF_NO_RECURSE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for version, exe in sorted(others.items()):
        for suite in ("test_session_weight.py", "test_handoff.py"):
            proc = subprocess.run([exe, str(ROOT / "tests" / suite)],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=900, env=env,
                                  stdin=subprocess.DEVNULL)
            label = "%s under Python %s" % (suite, version)
            if proc.returncode == 0:
                PASS.append(label)
            else:
                tail = "\n".join(
                    line for line in (proc.stdout or "").splitlines()
                    if "FAIL" in line)[:1500]
                FAIL.append("%s\n%s\n%s" % (label, tail, (proc.stderr or "")[-800:]))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        try:
            fn()
        except Exception as exc:
            import traceback
            FAIL.append("%s raised %s: %s\n%s" % (
                fn.__name__, type(exc).__name__, exc, traceback.format_exc(limit=3)))
    print("compat: %d passed, %d failed  (this Python: %s)"
          % (len(PASS), len(FAIL), sys.version.split()[0]))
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
