# Privacy

handoff runs on your own computer, inside Claude Code. It has no server and no account.

- **What it reads.** The size of the current context, and the conversation at the moment it is
  compacted.
- **What it writes.** Handoff files, as plain Markdown, under `~/.claude/handoffs/` on your
  computer. You can read, edit or delete them at any time.
- **What it sends.** Nothing to the author or to any other service. When the fallback has to write
  a handoff, it asks the model your Claude Code session already uses, through Claude Code itself,
  as any turn of the session does.
- **What it collects.** Nothing. There is no analytics, no telemetry and no log outside your
  computer.
- **The benchmark script** (`bench/benchmark.mjs`) reads the transcripts on your computer, prints
  numbers only, and sends nothing anywhere.

Questions: open an issue at https://github.com/salmanzafar949/claude-code-handoff/issues
