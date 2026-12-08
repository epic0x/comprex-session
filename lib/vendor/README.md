# Vendored projects

These are snapshots of other projects that solve the same problem: moving a long chat to a fresh session instead of compacting it. They are here as **reference only**. Our code does not import from this folder, our tests and lint skip it, and none of it runs.

Each folder holds the upstream source at the pinned commit, with its own `LICENSE` and `NOTICE` files unchanged. Copyright stays with the original authors under their licence.

## What was copied

- Only projects whose licence allows redistribution (MIT, Apache-2.0, BSD, Unlicense), checked with `gh api repos/<owner>/<repo>/license`.
- Source and docs at one pinned commit, shallow-cloned.
- Dropped: `.git`, `node_modules`, build output, lockfiles, binaries (images, video, archives, fonts), symlinks, and any file over 1 MB.
- The secret scan (our own patterns, then gitleaks with no allowlist) ran over every file. Files that tripped it were dropped, not edited. These were dropped this way, all test fixtures with key-shaped strings:
  - `JasperYang0609-openclaw-compact-handoff/scripts/test_compact_handoff_resilience.mjs`
  - `JasperYang0609-openclaw-compact-handoff/scripts/test_compact_handoff_p1c.mjs`
  - `yuzushi-dev-session-handoff/tests/test_checkpoint.py`
  - `yuzushi-dev-session-handoff/tests/compat/test_verify_client_compat.py`
- `earendil-works-pi` and `lucianghinda-superpowers-ruby` are partial copies: only the handoff files plus `LICENSE`, because the full repos are large and mostly unrelated.

"Idea" in the last column means we took a design idea and wrote our own code for it. No vendored code is copied into our plugins.

## Projects

| Project | Upstream | Pinned commit | Licence | Agent | What we took |
|---|---|---|---|---|---|
| Session Relay | https://github.com/ikuro4kin-dev/hermes-session-relay | `6a3a3f3ac26e03bf82a05e80d848ba72bcf4bd1b` | MIT | Hermes | Idea: hand off only while the chat is idle, and let the note ride the next real user message |
| OpenClaw Session Keeper | https://github.com/MoeAisaka/openclaw-session-keeper | `6061572e67395ef44ef790f96502bc75b4d1f1c1` | Apache-2.0 | OpenClaw | Idea: rotate the session behind a stable key with a reset that refuses to act if the session changed (our `expectedSessionId` guard) |
| OpenClaw Core Rotation | https://github.com/who96/openclaw-core-rotation | `6bc47d3d9d665340d479677f82678d95b5081ace` | MIT | OpenClaw | Idea: a circuit breaker on repeated rotations (our `max_consecutive_handoffs` / `maxConsecutiveHandoffs`) |
| hermes-agent-session-handoff | https://github.com/IRDcode/hermes-agent-session-handoff | `f7151c60bea27685e82462a14328c73892d7c59e` | MIT | Hermes | Idea: never hand off inside a sub-agent, cron run or delegated child |
| hermes-handoff | https://github.com/yuzushi-dev/hermes-handoff | `2bab6cf77a436544f58f5b528cd0d838e6d60309` | MIT | Hermes | Reference only |
| session-handoff | https://github.com/yuzushi-dev/session-handoff | `3e0b589c2344ac9fb77c9831d680d8f9afb2cc48` | MIT | Claude Code, Codex | Idea: re-inject only a pointer, not the whole checkpoint |
| claude-code-handoff | https://github.com/salmanzafar949/claude-code-handoff | `cffcc7a88e378a3f606191327fa669b7bd0a8fe2` | MIT | Claude Code | Idea: point at the full old transcript and search it only when an exact detail is needed |
| claude-handoff | https://github.com/REMvisual/claude-handoff | `3fd2a82ce34a0d7d9c38b773b3fe866162a2e6ac` | MIT | Claude Code | Reference only |
| anti-compact | https://github.com/joeblackwaslike/anti-compact | `0b2c321430e5b1e8c3bc5a05d8748acc684a5d67` | MIT | Claude Code | Reference only |
| auto-handoff | https://github.com/tushar9989/auto-handoff | `8484be08cbdd4a435bbe61fd7f236f0c40f30f5c` | Unlicense | Claude Code | Idea: each sub-agent keeps its own state, separate from the parent |
| claude-handoff | https://github.com/kylesnowschwartz/claude-handoff | `26f5b4c2a3360538fdd4c3735fd48dfb3ac27bc5` | MIT | Claude Code | Reference only |
| claude-code-context-handoff | https://github.com/who96/claude-code-context-handoff | `03537f66207169c75a6d7530b044ba6eeadb9232` | MIT | Claude Code | Reference only |
| handoff-claude-plugin | https://github.com/Navi-20/handoff-claude-plugin | `74a20fb1db89a8573ad1f216ceb86489900f8ca6` | MIT | Claude Code | Idea: keep failed items in the handoff so the next session does not repeat them |
| handoff | https://github.com/thepushkarp/handoff | `a5893a3cdacf04b6d76154adb0a76e4a66a59819` | MIT | Claude Code | Reference only |
| gemkeeper | https://github.com/adamoelz/gemkeeper | `a7cc3b238012f7500bfc8597383197b73fda6b5c` | MIT | Claude Code | Reference only |
| claude-code-handover | https://github.com/nrzz/claude-code-handover | `33ab8111c18ce8e4e1751f952e9dd6fb89374425` | MIT | Claude Code | Reference only |
| Succession | https://github.com/thecontinuitylayer/succession | `4623767a990912f5de1260b172413c5ba34b4de9` | MIT | Claude Code | Idea: check each claim in the note against the source before trusting it |
| opencode-v2-handoff | https://github.com/gilmetdinov/opencode-v2-handoff | `7c1f7899267a9e31e7dc93610179d644bdee375f` | MIT | OpenCode | Reference only |
| opencode-plugins (`handoff`) | https://github.com/Theblackcat98/opencode-plugins | `44b3fb11e1f3aadb49ab0df7c9cba6ce2c93059b` | MIT | OpenCode | Reference only |
| context-handoff | https://github.com/djhyes/context-handoff | `a35029596e3f56698d9d74a0d38ae4d091792069` | MIT | Codex | Reference only |
| openclaw-context-handoff | https://github.com/vinsew/openclaw-context-handoff | `181ebd7ac1e49f41054a99455dcaccc7a30d4776` | MIT | OpenClaw | Reference only |
| openclaw-compact-handoff | https://github.com/JasperYang0609/openclaw-compact-handoff | `56ca16dcd353b97a8c558ae59da60855a3319452` | MIT | OpenClaw | Reference only |
| Pi handoff example (partial) | https://github.com/earendil-works/pi | `fb3484a50bfcbb7e9611e6ec6187725526ba9946` | MIT | Pi | Reference only |
| superpowers-ruby handoff (partial) | https://github.com/lucianghinda/superpowers-ruby | `1824de0d63c9a153467f84aa7c27f285dc922217` | MIT | Claude Code, OpenCode | Reference only |

## Linked only (no licence, so no code copied)

These have no licence file, so we may not redistribute them. They are listed for credit and further reading.

- auto-context-handover: https://github.com/beefsack/auto-context-handover (OpenCode and many adapters). Its README names the gap our sub-agent list closes: "root successors cannot resume background children".
- Claude-Command-Suite `handoff-continue`: https://github.com/qdhenry/Claude-Command-Suite (Claude Code)
- opencode-session-handoff: https://github.com/bristena-op/opencode-session-handoff (OpenCode)
- opencode-handoff: https://github.com/dbolivar25/opencode-handoff (OpenCode)
- session-carryover: https://github.com/kagura-chen/openclaw-plugin-session-carryover (OpenClaw)
- Cline `new_task` rules: https://github.com/cline/prompts (Cline)

The fork https://github.com/preyevates/hermes-session-relay has the same code as Session Relay, so it is not copied twice.
