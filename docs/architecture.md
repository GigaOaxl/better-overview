# Architecture

Python only starts and manages the tmux workspace; tmux handles terminal rendering and I/O directly.

## Core Design

- No PTY wrapper sits between the terminal and the running CLIs. Once `bov` builds or updates panes, it exits.
- Everything runs on a separate tmux socket (`tmux -L bov`, overridable via `BOV_SOCK`) so it does not touch existing tmux sessions or configs.
- Only Python 3.11+ standard library modules are used (`tomllib`, `subprocess`, `fcntl`, `termios`, `unittest`).
- Session names are stored in the tmux pane option `@bov_name` instead of relying on terminal titles, because AI CLIs frequently overwrite pane titles.

## Modules

| File | Role |
|---|---|
| `bov.py` | CLI entry point, TOML validation, tmux orchestration, interactive setup prompt, F1/click menu, F2 session swap, themes, hooks. |
| `grids.py` | Layout calculator that outputs tmux layout strings (including the 16-bit tmux layout checksum) for 11 named snap-grids without invoking tmux. |
| `modules.py` | Read-only pane modules (`chat` and `status`), session discovery from `~/.claude/sessions`, context % calculation, cached quota lookup (`claude -p /usage`), and pane auto-sizing. |
| `usage.py` | Detects which providers the `bov` panes use, remembers called helpers until the pane closes, and reads or queries quotas and local costs. |
| `subagents.py` | Counts running Claude Code subagents per pane (`@bov_sub`) and renders the read-only popup. |
| `control.py` | Lead-session checks (`send`/`read`), `/proc` ancestor checks, file locking (`fcntl.flock`), confirmation-text filtering, prompt detection, and escaped audit logs. |
| `adopt.py` | Optional Linux-only live process adoption (`setpgid`, `reptyr`, `epoll_ctl`, and a grouped tmux mirror session). |
| `tools/ansi2png.py` | Converts `tmux capture-pane -e` ANSI output into PNG screenshots (uses Pillow, only needed for generating docs screenshots). |

## Layout Engine & Hooks

1. **Snap-Grids (`grids.py`):** Each grid defines column weights and vertical slots (for example `main-left = [(3, 1), (2, 2)]`). Unused slots collapse; extra panes stack in the last column.
2. **Automatic Relayout:** Global tmux hooks (`client-resized`, `pane-exited`) call `bov relayout --changed`. A stored signature (`@bov_sig = "<panes>x<width>x<height>"`) avoids hook loops.
3. **Manual Resize Preservation:** An `after-resize-pane` hook sets `@bov_custom = 1` when you drag a border manually. Terminal resizes then keep those proportions until the pane count changes or you run `bov layout`.
4. **Small-Terminal Fallback:** If a grid does not fit the terminal size, `bov` falls back to tmux's `tiled` preset.

## Read-Only Modules (`modules.py`)

### Status Module (`type = "status"`)
- Reads `~/.claude/sessions/*.json` and checks whether each PID exists in `/proc/<pid>`.
- Maps Claude PIDs to `bov` pane names via `ps` and `tmux list-panes`, including PIDs moved via `adopt.py`/`reptyr`.
- Reads the end of each session transcript (`~/.claude/projects/*/*.jsonl`) to estimate context fill percentage (against a 200k or 1M token window).
- Shows usage per provider (`usage.py`) only for providers in use or pinned with `bov always`.
- Caches 5-hour and weekly quota usage in `~/.bov/limits.json` via a background `claude -p /usage --no-session-persistence` call (rate-limited with a lock file).
- Resizes its own pane to match the rendered content height or width.

### Chat Module (`type = "chat"`)
- Tails Claude Code transcripts (`~/.claude/projects/*/*.jsonl`) incrementally by tracking byte offsets per file.
- Extracts outgoing `SendMessage` tool calls and incoming `<cross-session-message>` queue entries.
- Deduplicates sender and receiver copies within a 30-second window while keeping distinct broadcast recipients separate.
- Strips control characters and redraws on `SIGWINCH`.

## Live Session Adoption (`adopt.py`)

When `reptyr` and `gdb` have `cap_sys_ptrace` (Linux only), `bov grab` runs `adopt.py`:
1. Moves child processes (such as MCP servers) out of the target process group via `setpgid(0, 0)` so `reptyr` accepts the process.
2. Runs `reptyr <pid>` inside the new `bov` pane to reattach the controlling TTY and file descriptors.
3. Scans `/proc/<pid>/fdinfo/*` for `eventpoll` descriptors pointing to the old PTY and registers them on the new PTY via `epoll_ctl` so Bun/Node event loops keep receiving input.
4. Attaches the original terminal shell to a grouped tmux mirror session (`destroy-unattached on`, status bar off) zoomed onto the adopted pane. Closing the old window leaves the session running in `bov`.

## Measured Startup Times

Measured on Linux (Python 3.12, tmux 3.4, 3 to 4 sessions):
- `bov start` (2 workspaces, 4 sessions): ~0.28 s
- `bov add`: ~0.11 s
- `bov drop`: ~0.09 s

Most of this time is Python and tmux process startup. Existing sessions are never restarted when other panes are added or closed.
