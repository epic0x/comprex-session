# Handoff
<!-- handoff-session: 11111111-2222-3333-4444-555555555555 -->
_Auto-written from the manual compaction summary at 2026-11-30 14:12 UTC by the handoff plugin._

# Handoff — handoff Claude Code plugin

## 1. Goal
- Build a shareable Claude Code plugin called "handoff". On every compaction it:
  - shapes the summary into 6 sections, with section 5 holding `- FAILED:` bullets;
  - overwrites `handoff.md` in the project root;
  - makes Claude read that file and continue.
- Also in scope: the `/handoff` skill, the README, and the shareable zip.
- The user's standing request: "no icon needed, just test everything and give the plugin with out errors, without bug".
- Definition of done:
  - all tests pass;
  - the installed copy is synced;
  - the zip is sent;
  - a live `/compact` works correctly.
- The user stated no security constraints. Keep the user's email private.

## 2. Where things stand
- **Bug found by the live `/compact` at 14:06 UTC:**
  - The SessionStart message, created at 14:06:54.922, said handoff.md "was not updated". PostCompact actually wrote it at 14:06:55.255.
  - Cause: Claude Code can run SessionStart(compact) before PostCompact has finished.
  - The 13:48 live test passed only because the older file happened to be under 10 minutes old.
- **Fix (done and tested):**
  - pre-compact.js writes `os.tmpdir()/handoff-<session_id>.start`, containing `Date.now()`.
  - after-compact.js reads that stamp, then deletes it. Without a stamp it uses "now minus 10 minutes".
  - If handoff.md's modified time is at or after the stamp, Claude gets the definite "read it" message.
  - Otherwise Claude is told to read it and check that its `_Auto-written ... at <time> UTC` line is at or after `utcMinute(stamp)` UTC. If the file is missing or older, Claude should continue from the summary and not rely on it.
- **Tests:**
  - race.js: 12/12. It covers SessionStart running before PostCompact, PostCompact running first, a failed write, a missing file, no session ID, and session ID sanitising.
  - edge.js: 26/26.
  - harness.js: 20/20, on both the source folder and the cache. Line 74 was updated to expect the conditional message for a missing file.
- **Other checks:**
  - The installed copy is synced (CACHE_SAME).
  - Zip rebuilt: 8854 bytes, 9 entries, 0 mismatches, 0 backslash names. Sent to the user.
  - `claude plugin validate`: passed. The only warning is the icon, which the user does not want.
  - Stamp files left in `$TEMP` by the tests were removed.
- **In progress:** the user is running `/compact` (this one) as the live check of the fix. The result is unverified.

## 3. Files involved
- `C:\Users\<you>\handoff-claude-plugin\.claude-plugin\plugin.json`: manifest, version 1.0.0, unchanged.
- `.claude-plugin\marketplace.json`: the "handoff-local" marketplace.
- `hooks\hooks.json`: PreCompact, PostCompact and SessionStart (matcher "compact"), each running a node script with a 30-second timeout.
- `scripts\common.js`:
  - `readInput`, with byte-order-mark stripping;
  - `handoffPath`;
  - `stampPath(input)`: `os.tmpdir()/handoff-${id}.start`, where `id` is the session_id with characters other than `[\w-]` replaced by `_`, or "nosession";
  - `utcMinute(ms)`, which returns `YYYY-MM-DD HH:MM`;
  - `PREFIX` and `FAILED_RE`, including the bold forms;
  - `failedLines`, `failedKey`, `sessionOf`, `previousFailed`.
- `scripts\pre-compact.js`: writes the stamp, then prints the instructions plus this session's earlier FAILED items.
- `scripts\post-compact.js`:
  - `cleanSummary`;
  - the session marker;
  - the header time via `utcMinute`;
  - FAILED carry-over;
  - a tmp file plus rename, with a direct-write fallback.
- `scripts\after-compact.js`: the order-independent freshness check described above.
- `skills\handoff\SKILL.md`: the manual skill. It keeps the `<!-- handoff-session -->` line.
- `README.md`: the docs.
- `C:\Users\<you>\handoff-claude-plugin.zip`: the shareable zip, 8854 bytes.
- `C:\Users\<you>\.claude\plugins\cache\handoff-local\handoff\1.0.0\`: the installed copy Claude Code runs.
- Test and build scripts in `<scratchpad>\`:
  - `harness.js`, which needs the scripts directory as its argument;
  - `edge.js`;
  - `race.js` (new);
  - `mkzip.py`;
  - `zipchk.py`.
- `C:\project\handoff.md`: the live output file.

## 4. What changed
- **Kept:**
  - common.js: added `os`, `stampPath` and `utcMinute`, and exported both.
  - pre-compact.js: writes the stamp.
  - post-compact.js: uses `utcMinute`.
  - after-compact.js: rewritten to be independent of hook order.
  - harness.js line 74: updated.
  - race.js: added.
  - Cache synced and zip rebuilt.
- **Kept (earlier):**
  - Bold FAILED forms recognised.
  - Byte-order mark stripped from input.
  - Direct-write fallback in post-compact.js.
  - SKILL.md marker rule.
  - Missing-file branch.
  - Tag cleanup.
  - README Update and Uninstall sections.
  - The earlier 7 review fixes.
  - The plugin installed with the CLI.

## 5. What failed and why
- FAILED: Enabling the plugin only through settings.json (`extraKnownMarketplaces` + `enabledPlugins`) did not install it - `claude plugin details` said "Marketplace 'handoff-local' not found in configuration". The plugin was missing from known_marketplaces.json and the cache, so the first `/compact` wrote no handoff.md and produced a default-format summary.
- FAILED: The first zip rebuild included the stray nested `handoff-claude-plugin/handoff-claude-plugin/` folder - a leftover from an earlier unzip test. It was deleted and the zip rebuilt.
- FAILED: An inline Python heredoc with a Windows path "C:\Users\..." - SyntaxError (unicode escape). Fixed with a raw string in a temp .py file.
- FAILED: PowerShell 5.1 Compress-Archive - it stored backslash paths in the zip, which break on Mac and Linux. Replaced with an explicit zip build that uses "/" paths.
- FAILED: The first real handoff.md saved compact_summary unchanged - it contained Claude Code's `<analysis>` block and `<summary>` tags. Fixed with the regex cleanup.
- FAILED: Editing only the source folder - Claude Code runs the copy in `~/.claude/plugins/cache/handoff-local/handoff/1.0.0/`, so that copy must be updated by hand.
- FAILED: A global `<\/?summary>` strip - it also deleted literal `<summary>` mentions inside the text, leaving "`` tags". Replaced by unwrapping only the outer `<summary>…</summary>`.
- FAILED: `failedLines` matching any line containing "FAILED:" - spec and description lines were carried over as failures. Fixed to match only lines that start with an optional bullet or number followed by "FAILED:".
- FAILED: Editing the regexes through a Node script made of JS template and replace strings - it stripped the backslashes (for example `[sS]`). Repaired with a Python script that uses raw strings.
- FAILED: The Edit tool - refused because the file had not been read, or had changed since it was read. Python was used instead.
- FAILED: The unanchored unwrap `/<summary>([\s\S]*)<\/summary>/` - with no wrapper it would keep only the text between the first and last inline tag mentions. Replaced by whole-line anchored matching.
- FAILED: Running `harness.js` with no argument - crashed with `path.join` undefined, because it needs the target directory as argv[2].
- FAILED: `mkzip.ps1` - blocked by the PowerShell execution policy (UnauthorizedAccess). Replaced with `mkzip.py`.
- FAILED: An inline Python zip check with `'\\'` - unterminated-string SyntaxError. Fixed with `chr(92)` in zipchk.py.
- FAILED: A Python patch of post-compact.js and SKILL.md - its assertion failed because of a `\n` escaping mismatch, so only common.js was patched. The other two were edited with the Edit tool after Read.
- FAILED: A Python edit to edge.js - it turned `\\n` into real newlines inside a JS string literal, causing a SyntaxError. Fixed with the Edit tool and `String.fromCharCode(10)`.
- FAILED: Input piped from PowerShell - it carried a UTF-8 byte-order mark, so `JSON.parse` failed ("no compact_summary received"). Fixed by stripping `\uFEFF` in readInput.
- FAILED: Replaying `$TEMP/handoff.bak.md` directly - it showed 4 tag lines because that file is a saved handoff.md with the plugin header in front, not the raw summary. Removing the first 3 lines gave 0 tag lines.
- FAILED: Three test failures - they were test bugs, not plugin bugs: the old "was not updated" wording was still expected for a missing file; extra whitespace in a case-sensitive comparison; and the test order left an unmarked file, which counts as the same session by design. All three tests were corrected.
- FAILED: The after-compact freshness check using "handoff.md modified in the last 10 minutes" - SessionStart(compact) ran at 14:06:54.922, before PostCompact wrote the file at 14:06:55.255. It saw the 18-minute-old file and wrongly said "not updated". Replaced by the PreCompact start stamp plus the conditional header-time message.
- FAILED: harness test 74 still expected "not found" for a missing file - after the redesign, a missing file gives the conditional "read it, missing or older → do not rely on it" message. The test was updated.

## 6. What to do next
1. After this `/compact`, check the SessionStart message Claude received:
   - expected: either the definite "read it" message, or the conditional one with a minute to compare;
   - it must not be the old "was not updated by this compaction, so" wording.
2. Check `C:\project\handoff.md`:
   - its modified time matches this compaction, and its `_Auto-written ... at <time> UTC` line is at or after the compaction start;
   - it has 6 `## N.` headings and no wrapper tag lines;
   - section 5 keeps all the FAILED items listed above;
   - it has the session marker `11111111-2222-3333-4444-555555555555`.
3. Confirm no `handoff-11111111-....start` stamp file is left in `$TEMP`, and no `.handoff.md.*.tmp` file in the project root.
4. Report the live result to the user. If anything fails, fix it, rerun race.js, edge.js and harness.js (for both the source and the cache), sync the cache, rebuild the zip with mkzip.py, check it with zipchk.py, and send it.

## Earlier FAILED items (carried over)
- FAILED: Enabling the plugin only through settings.json (`extraKnownMarketplaces` + `enabledPlugins`) did not install it. `claude plugin details` said "Marketplace 'handoff-local' not found in configuration", the plugin was missing from known_marketplaces.json and the plugin cache, so the first `/compact` wrote no handoff.md and produced a default-format summary.
- FAILED: The first zip rebuild included the stray nested `handoff-claude-plugin/handoff-claude-plugin/` folder, a leftover from an earlier unzip test. It was deleted and the zip rebuilt.
- FAILED: An inline Python heredoc with a Windows path "C:\Users\..." raised a SyntaxError (unicode escape). Fixed with a raw string in a temp .py file.
- FAILED: PowerShell 5.1 Compress-Archive stored backslash paths in the zip, which break on Mac and Linux. Replaced with an explicit zip build that uses "/" paths.
- FAILED: The first real handoff.md contained Claude Code's `<analysis>` block and `<summary>` tags, because post-compact.js saved compact_summary unchanged. Fixed with the regex cleanup.
- FAILED: Editing only the source folder does not change the running plugin, because Claude Code runs the copy in `~/.claude/plugins/cache/handoff-local/handoff/1.0.0/`. That copy had to be updated by hand.
- FAILED: A global `<\/?summary>` strip also deleted literal `<summary>` mentions inside the text, leaving "`` tags". It was replaced by unwrapping only the outer `<summary>…</summary>`.
- FAILED: `failedLines` matched any line containing "FAILED:", so spec and description lines were carried over as failures. It was fixed to match only lines that start with an optional bullet or number followed by "FAILED:".
- FAILED: Editing the regexes through a Node script made of JS template and replace strings stripped the backslashes (for example `[sS]`). They were repaired with a Python script that uses raw strings.
- FAILED: The Edit tool was refused because the file had not been read, or had changed since it was read. Python was used instead.
- FAILED: The previous unanchored unwrap, `/<summary>([\s\S]*)<\/summary>/`, would keep only the text between the first and last inline tag mentions when the summary had no wrapper. It was replaced by whole-line anchored matching.
- FAILED: Running `harness.js` with no argument crashed with `path.join` undefined, because it needs the target directory as argv[2].
- FAILED: `mkzip.ps1` was blocked by the PowerShell execution policy (UnauthorizedAccess). Replaced with `mkzip.py`.
- FAILED: The inline Python zip check with `'\\'` hit an unterminated-string SyntaxError. Fixed with `chr(92)` in zipchk.py.
- FAILED: A Python patch of post-compact.js and SKILL.md failed its assertion because of a `\n` escaping mismatch; only common.js was patched. The other two were done with the Edit tool after Read.
- FAILED: A Python edit to edge.js turned `\\n` into real newlines inside a JS string literal, causing a SyntaxError. Fixed with the Edit tool and `String.fromCharCode(10)`.
- FAILED: Input piped from PowerShell carried a UTF-8 byte-order mark, so `JSON.parse` failed ("no compact_summary received"). Fixed by stripping `\uFEFF` in readInput.
- FAILED: Replaying `$TEMP/handoff.bak.md` directly showed 4 tag lines, because that file is a saved handoff.md with the plugin's header in front, not the raw summary. Removing the first 3 lines gave 0 tag lines.
- FAILED: Three test failures were test bugs, not plugin bugs:
