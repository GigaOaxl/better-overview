# Security Model & Boundaries

Most parts of `better-overview` (`bov`) are read-only. The two features that perform actions on other processes (Lead Session Control and Live Session Adoption) are opt-in and documented below.

## 1. Read-Only Defaults

- The `chat` module and the subagent popup only read Claude Code files (`sessions/` and `projects/` in your Claude config folders).
- The status bar and `status` module additionally read, for processes running in `bov` panes: `CLAUDE_CONFIG_DIR` from `/proc/<pid>/environ`, the `Bash` commands in their Claude transcripts (to notice called helpers such as `codex` or `agy`), Codex session files, and the `session` table of the opencode database (opened read-only; other tables hold credentials and are not queried).
- To get quotas they start the vendors' own tools in the background: `claude -p /usage`, `agy usage`, and `cursor-agent` in a hidden tmux server. For Cursor, `bov` confirms "trust this folder" only for its own empty folder `~/.bov/cursor-abfrage` and presses Enter only once the `/usage` command is offered, so no prompt is sent to a model.
- Results are cached under `~/.bov/`.
- Control characters and escape sequences are stripped from transcript lines before rendering in `chat`.
- Concurrent `bov add` calls are serialized via `~/.bov/lock` (`fcntl.flock`).

## 2. Lead Session Control (`bov send` / `bov read`)

Lead session control lets one pane send instructions to and read output from worker panes while preventing accidental self-elevation or one agent approving another agent's permission prompt.

### Active Checks (No Bypass Flags)

| Rule | Implementation |
|---|---|
| Opt-in only | Disabled unless `[control] lead = "..."` is configured in TOML or `bov lead` is run from outside `bov`. |
| No self-promotion | `bov lead` refuses to run from inside the `bov` server by checking both `TMUX` and `/proc` ancestor PIDs. |
| Pane-ID binding | Access is tied to `@bov_lead_pane` (the tmux pane ID `%N`), not only the pane name. Deleting and recreating a pane with the same name revokes access until re-enabled externally. |
| Process-tree check | `bov send` and `bov read` verify that the caller is a real descendant of the lead pane's PID. Spoofing `TMUX` or `TMUX_PANE` does not work. |
| Allowlist & no self-send | Optional `[control] targets = [...]` limits reachable panes. Sending to the lead pane itself is always rejected. |
| Peer tag | Messages are sent literally (`send-keys -l`) with the prefix `[bov lead <name>] ` so the target can distinguish peer messages from user input. |
| Permission prompt filter | Rejects empty input, strings over 2,000 chars, control characters, newlines, and confirmation-like answers (`y`, `yes`, `ja`, `1`, `2`, `3`, `ok`, `enter`, `esc`, including Unicode/punctuation variants). Also checks the last 15 lines of the target pane and blocks sending if a permission prompt pattern is visible (`Do you want to`, `(y/n)`, `allow once/always`, `Esc to cancel`, `approve`, etc.). |
| Audit log | Every allowed and rejected call is appended (escaped via `repr()`) to `~/.bov/control.log`. |

### Known Limits

- Prompt detection is a regex check on the last 15 lines, not a guarantee against every custom prompt layout.
- This protects against mistakes, peer-agent prompt injection through `bov`, and accidental self-elevation. It cannot stop a malicious process running as the same OS user, since that user can already call `tmux send-keys` directly.
- The `[bov lead ...]` prefix is plain text; the receiving agent should be instructed to treat those lines as peer messages without user approval rights.

## 3. Live Session Adoption (`adopt.py`, Optional, Linux Only)

By default, `bov grab` sends `SIGTERM` to the old session and runs `claude --resume` in `bov`, which needs no special permissions.

If you enable live process adoption with `reptyr` and `gdb`:
- Setting `cap_sys_ptrace=ep` on `/usr/bin/gdb` allows `gdb` to attach to processes owned by your user, bypassing Linux Yama `ptrace_scope=1`.
- Only use this on a trusted workstation where you accept that trade-off.
- `adopt.py` depends on observed Bun/Node `epoll` behavior in Linux `/proc/<pid>/fdinfo` and should be re-tested after major CLI runtime updates.
