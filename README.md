# bark-axi

[![PyPI](https://img.shields.io/pypi/v/bark-axi)](https://pypi.org/project/bark-axi/)

Agent-ergonomic (AXI) CLI for sending iPhone push notifications through [Bark](https://github.com/Finb/Bark).

`bark-axi` is a Python 3.11+ command-line tool designed for autonomous agents, scripts, and operators. It keeps your Bark device key and optional AES encryption key in a `0600` user config file (or environment variables) so agents never see or repeat credentials, emits compact [TOON](https://toonformat.dev/) output on stdout, and translates errors into structured, actionable responses.

Agents load the bundled skill at `.agents/skills/bark-axi/SKILL.md` when a task calls for a push. Bare `bark-axi` shows local readiness and next steps without a network request. For session-start readiness, opt in to the Claude Code, Codex, or OpenCode integration.

## Install

Install with `uv` or `pipx` (Python 3.11+ required). Stable releases are published to [PyPI](https://pypi.org/project/bark-axi/):

```sh
uv tool install bark-axi
```

or with `pipx`:

```sh
pipx install bark-axi
```

Or install the pinned `v0.1.4` release directly from GitHub:

```sh
uv tool install 'git+https://github.com/ddbaron/bark-axi@v0.1.4'
```

or with `pipx`:

```sh
pipx install 'git+https://github.com/ddbaron/bark-axi@v0.1.4'
```

Install the agent skill (optional):

```sh
npx skills add https://github.com/ddbaron/bark-axi/tree/v0.1.4/.agents/skills/bark-axi --skill bark-axi
```

## Session-start readiness

Run from your project root to opt in for the current project. Add `--user` to use user-level settings.

```sh
bark-axi setup hooks --dry-run
bark-axi setup hooks
bark-axi setup hooks --status
bark-axi setup hooks --uninstall
```

The installer adds only the Bark integration: a `SessionStart` hook in Claude Code's `.claude/settings.json`, a `SessionStart` hook in Codex's `.codex/hooks.json`, and a managed plugin at OpenCode's `.opencode/plugins/bark-axi.js`. With `--user`, the same files live under `~/.claude`, `~/.codex`, and OpenCode's config directory: `OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode`. `CLAUDE_CONFIG_DIR` and `CODEX_HOME` override the Claude Code and Codex locations. Run the install command again to repair a moved executable or a stale plugin. An unchanged install reports `changed: false`. An unmanaged file at the OpenCode plugin path is reported as `conflict` by `--status`, refused by install, and left untouched by `--uninstall`. In Codex, review and trust the new or repaired definition through `/hooks`. Current Codex enables hooks by default. If you disabled hooks, enable `[features].hooks` in Codex first. Restart OpenCode after an install or repair so it loads the plugin. With `--user`, symlinked configuration files and directories are followed and updated in place, so dotfile-managed configs work. Project-scope setup refuses a symlinked target and leaves it untouched.

`bark-axi context` is the command run at session start. It emits one compact TOON block with configuration status, server origin, and readiness. With a device key configured, it checks `GET /ping` with a two-second budget and exits successfully even if Bark is unavailable. The probe sends no push and records no activity.

## Setup

### 1. Get your Bark device key

1. Install the free **Bark** app on your iPhone from the App Store ([github.com/Finb/Bark](https://github.com/Finb/Bark)).
2. Open Bark, allow push notifications, and copy your **device key** from the sample URL shown in the app (`https://api.day.app/<DEVICE_KEY>/...`).

### 2. Store credentials locally (0600)

Save your device key to `~/.config/bark-axi/config.json` (created atomically with `0600` permissions inside a `0700` directory). Piping via stdin keeps the key out of shell history and process listings:

```sh
read -r -s KEY; printf '%s' "$KEY" | bark-axi config --device-key-stdin; unset KEY
```

Check configuration and server reachability without sending a push:

```sh
bark-axi doctor
```

Send an explicit test notification to your iPhone when you are ready:

```sh
bark-axi test
```

### 3. Optional: End-to-end encryption (AES-CBC)

Bark supports client-side AES encryption so neither the Bark server nor APNs can read your notification title or body.

1. In the Bark iOS app, open **Push Encryption** and choose **AES-128-CBC** (16-character key), **AES-192-CBC** (24-character key), or **AES-256-CBC** (32-character key). The key must be ASCII so its character count matches its AES byte length.
2. Store the same key in `bark-axi`:

```sh
read -r -s AES_KEY; printf '%s' "$AES_KEY" | bark-axi config --encryption-key-stdin; unset AES_KEY
```

`bark-axi` generates a fresh random 16-character IV for every push and sends it alongside `ciphertext`.

### 4. Optional: Self-hosted Bark server

To use your own [Finb/bark-server](https://github.com/Finb/bark-server) instance (for example via Docker `finab/bark-server`):

```sh
bark-axi config --server https://bark.example.com
```

### Environment variables

Environment variables override values in `~/.config/bark-axi/config.json`:

- `BARK_AXI_SERVER` - Bark server URL (default: `https://api.day.app`)
- `BARK_AXI_DEVICE_KEY` - Bark device key
- `BARK_AXI_ENCRYPTION_KEY` - optional 16, 24, or 32-character ASCII AES-CBC key
- `BARK_AXI_CONFIG` - override config file path

Credentials are never printed in stdout, stderr, errors, logs, or `doctor` output.

## Examples

```sh
# Orientation view (local only, no network call)
bark-axi

# Simple push notification
bark-axi send "Long build finished"

# PR ready notification with priority, group, and tap URL
bark-axi send \
  --title "PR Ready" \
  --level timeSensitive \
  --group ci \
  --url https://github.com/ddbaron/bark-axi/pull/1 \
  "All checks are green"

# Critical alert with alarm sound and badge
bark-axi send \
  --title "Disk Almost Full" \
  --level critical \
  --sound alarm \
  --badge 1 \
  --body "Root volume reached 95%"

# Health check (checks config, permissions, and GET /ping without sending a push)
bark-axi doctor

# Local-only check without network access
bark-axi doctor --offline

# Show a complete redacted ping message
bark-axi doctor --full

# Explicit test send
bark-axi test
```

## Privacy note about the public relay

By default, `bark-axi` sends requests to the public Bark server at `https://api.day.app`, which relays notifications to Apple Push Notification service (APNs). Without end-to-end encryption enabled, the public relay can see your notification title, body, group, and URL in transit.

If you send sensitive operational details, either:

1. Enable **end-to-end AES encryption** (`bark-axi config --encryption-key-stdin`) so the relay only sees opaque `ciphertext`, and/or
2. **Self-host** `Finb/bark-server` (`bark-axi config --server https://...`).

## Output and exit codes

- **stdout**: compact TOON document (or bare version string for `--version`, `-v`, `-V`)
- **stderr**: empty on normal operation
- **Next steps**: responses with follow-up commands include a `help` array, including errors.
- **Diagnostics**: `doctor` reports `problem_count`, including zero. Ping messages over the 500-character preview include `ping_message_original_chars` and a `doctor --full` hint. `config`, `doctor`, `send`, and `test` show the full configured server URL, including any base path; the bare home view and `context` show only the origin. Configured keys are redacted.
- **Exit codes**: `0` success, `1` configuration/network/server failure, `2` usage error

## Development

```sh
uv venv .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt -e .
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python scripts/check_line_counts.py
```

Run the optional Docker integration test against a local `finab/bark-server` container (uses a fake unregistered key and never sends a real push):

```sh
BARK_AXI_DOCKER_TEST=1 .venv/bin/pytest -m integration -v
```
