# Security policy

## Supported versions

Only the latest release receives fixes.

## What the plugin does

- The hook scripts run locally with Node.js, have no npm dependencies and make no network requests.
- They read the hook input Claude Code (or Qwen Code) sends on stdin, and write only `handoff.md` in the project folder plus a small timestamp file in the system temp folder.
- `scripts/install.js` only writes the paths it prints (use `--dry-run` to see them first).
- Claude is told to keep passwords, API keys and other secrets out of `handoff.md`, but the file holds a summary of your session: add it to `.gitignore` if the project is shared.

## Reporting a vulnerability

Please report security problems privately through GitHub's **Report a vulnerability** button on the [Security tab](https://github.com/Navi-20/handoff-claude-plugin/security/advisories/new), not in a public issue. You should get a reply within 7 days.
