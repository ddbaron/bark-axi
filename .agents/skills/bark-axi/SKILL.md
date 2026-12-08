---
name: bark-axi
description: "Send iPhone push notifications through Bark with compact TOON output. Use when notifying the user that a long job finished, a PR is ready, or an alert needs attention."
---

# bark-axi

Use `bark-axi` from the shell when a task calls for an iPhone push notification via Bark.

## Readiness

If the session includes a `bark-axi context` block, read its `ready` field before sending. When needed, run `bark-axi context` for a fresh two-second reachability check. The optional `bark-axi setup hooks` command enables this context in Claude Code, Codex, and OpenCode. Set up hooks only on explicit request.

```sh
bark-axi --version
bark-axi doctor
```

- `bark-axi` (no arguments) prints local configuration status and next steps without a network call.
- `bark-axi doctor` checks config, permissions, and Bark reachability (`GET /ping`) without sending. Use `--offline` for local checks or `--full` for the complete redacted ping message when a preview is truncated.
- Credentials (`device_key`, `encryption_key`) live in `~/.config/bark-axi/config.json` (mode `0600`) or `BARK_AXI_*` environment variables. Never ask for, print, or pass secrets in chat or logs. If `device_key` is missing, tell the user to run `bark-axi config --device-key-stdin`.

## Send a notification

```sh
bark-axi send "Build finished"
bark-axi send --title "PR Ready" --level timeSensitive --group ci --url https://github.com/org/repo/pull/42 "Checks are green"
bark-axi send --title "Deploy Alert" --level critical --sound alarm --body "Production health check failed"
```

- Supply the body as a single positional argument or with `--body TEXT` (not both).
- `--level` accepts `active`, `timeSensitive`, `passive`, or `critical`.
- Optional flags: `--title`, `--subtitle`, `--group`, `--url`, `--sound`, `--icon`, `--badge N`, `--call`, `--copy TEXT`, `--auto-copy`.
- If an AES encryption key is configured, `bark-axi` automatically encrypts the JSON payload end-to-end (AES-128/192/256-CBC with PKCS7 padding and a random IV per push) before sending it to the Bark server. The key is 16, 24, or 32 ASCII characters.

## Explicit test send

```sh
bark-axi test
```

Use `bark-axi test` only when the user explicitly asks to verify push delivery to their iPhone.

## Output and errors

Normal output is one TOON document on stdout. Bare `--version`, `-v`, and `-V` print a single version line.

Exit codes: `0` success, `1` configuration/network/server failure, `2` invalid command usage. Errors contain an `error` message and a `help` array of corrective commands on stdout. Doctor reports `problem_count`, including zero. `config`, `doctor`, `send`, and `test` show the full configured server URL, including any base path; the bare home view and `context` show only the origin. Configured keys are redacted.
