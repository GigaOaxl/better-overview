# better-overview (`bov`)

**English** | [Deutsch](README.de.md)

A tmux workspace launcher for running multiple AI CLI sessions (Claude Code, Gemini CLI, Codex, shells, test runners) side by side in one terminal.

![Norton theme, Backend workspace with 4 CLI sessions](docs/screenshots/01-norton-workspace.png)

## What it does

When you run several CLI agents at once in separate terminal tabs, you lose track of which one is working, waiting for input, or done. `bov` groups your sessions into named workspaces on its own tmux server (`tmux -L bov`), so it never interferes with your regular tmux setup.

- `bov` only creates and manages the layout. tmux handles all rendering and terminal I/O directly, with no wrapper process sitting in between.
- Written in plain Python 3.11+ using only the standard library. No third-party runtime packages are needed.
- Works with any terminal command: Claude Code, Gemini CLI, Codex, bash/zsh, log tailers, dev servers.
- Sessions are added manually or picked via `bov grab`. Nothing is taken over automatically.
- Includes read-only info panes for live Claude Code session status (busy/idle, context fill %), usage per AI provider and cross-session agent chat logs.
- Shows running Claude Code subagents per session and lets you watch them in a popup.
- Running `bov` without a config file starts an interactive setup prompt.

## Structure

```text
┌─ Terminal ──────────────────────────────────────────────────────────┐
│ ┌ Workspace "Backend" ──────────────┐ ┌ Workspace "Frontend" ─────┐ │
│ │ ┌ claude: api ┐ ┌ claude: tests ┐ │ │ ┌ claude: ui ───────────┐ │ │
│ │ └─────────────┘ └───────────────┘ │ │ └───────────────────────┘ │ │
│ │ ┌ gemini: rev ┐ ┌ shell: logs   ┐ │ │ ┌ Agent Chat (module)   ┐ │ │
│ │ └─────────────┘ └───────────────┘ │ │ └───────────────────────┘ │ │
│ └───────────────────────────────────┘ └───────────────────────────┘ │
│ [ Menu ] 1:Backend* 2:Frontend         2 busy, 1 idle · 5h 18%      │
└─────────────────────────────────────────────────────────────────────┘
  Session = CLI process or module | Workspace = tmux window | Theme = borders & colors
```

More technical details are in [docs/architecture.md](docs/architecture.md).

## Requirements & Installation

- Linux or Windows with WSL2 (a separate native Windows approach without tmux may follow later)
- `tmux` 3.2 or newer (3.7 or newer for the clickable subagent box in the top right corner of a session)
- Python 3.11 or newer
- Optional (Linux only, experimental): `reptyr` and `gdb` if you want `bov grab` to move running sessions without restarting them

### Option 1: Clone and symlink

```bash
git clone https://github.com/GigaOaxl/better-overview.git
cd better-overview
ln -s "$PWD/bov.py" ~/.local/bin/bov    # make sure ~/.local/bin is in your PATH
bov
```

### Option 2: Install with `pipx` or `uv`

```bash
pipx install git+https://github.com/GigaOaxl/better-overview.git
# or
uv tool install git+https://github.com/GigaOaxl/better-overview.git
```

**Windows users:** Install [WSL2](https://learn.microsoft.com/en-us/windows/wsl/install) (for example Ubuntu), install tmux with `sudo apt install tmux`, and run `bov` inside WSL2. Because `bov` relies directly on tmux and Linux/POSIX process APIs, there is currently no standalone Windows `.exe`.

## Quickstart

Run `bov` with no arguments:
- If a `bov` server is already running, it reattaches to it.
- If `./bov.toml` or `~/.bov/bov.toml` exists, it loads that layout.
- Otherwise, a short interactive prompt lets you pull in running Claude Code sessions or start new ones.

Mouse support is enabled (click to switch panes, scroll wheel to scroll). To open the menu inside `bov`, click the menu label in the bottom-left corner, press `F1`, or press `Ctrl+b` then `m`.

```bash
bov                         # attach, load bov.toml, or run interactive setup
bov grab                    # pick running Claude sessions and move/resume them into bov
bov add <name> <cmd>        # add a session to the active workspace
bov layout <grid>           # switch the layout of the active workspace
bov drop <name>             # close and remove a session
bov stop                    # stop the bov tmux server
```

## Snap-Grids

You can set a fixed grid in your TOML config (`layout = "quad"`) or switch layouts live with `bov layout <workspace> <grid>`. Grids recalculate automatically when the terminal is resized or when panes are added or closed. If you drag a pane border manually with the mouse, `bov` keeps those custom proportions across terminal resizes until the number of panes changes or you apply a grid again.

```text
full        half        left-wide   right-wide  thirds      center
[   1   ]   [ 1 | 2 ]   [ 1  | 2]   [1 |  2 ]   [1|2|3]     [1| 2 |3]

main-left   main-right  quad        sixer       nine
[ 1 |2]     [2| 1 ]     [1|3]       [1|3|5]     [1|4|7]
[   |3]     [3|   ]     [2|4]       [2|4|6]     [2|5|8]
                                                [3|6|9]
```

Standard tmux presets also work: `tiled` (default), `even-horizontal`, `even-vertical`, `main-horizontal`, `main-vertical`.

| `quad` (4 sessions) | `main-left` (3 sessions) | `sixer` (6 sessions) |
|---|---|---|
| ![quad](docs/screenshots/03-grid-quad.png) | ![main-left](docs/screenshots/03-grid-main-left.png) | ![sixer](docs/screenshots/03-grid-sixer.png) |

## Built-in Modules

Instead of `cmd`, a session entry can set `type` to open a read-only info pane:

| `type` | What it shows |
|---|---|
| `chat` | Cross-session messages (`SendMessage`) read incrementally from `~/.claude/projects/*/*.jsonl` and deduplicated between sender and receiver. Keys: `Up/Down` to select, `Enter` to expand/collapse, `e` to expand/collapse all, `q` to quit. |
| `status` | Live list of running Claude Code sessions (`busy`/`idle`), context window usage in %, workspace name, and [usage per provider](#usage-per-provider-and-subagents). Resizes its pane to fit the content. |

```toml
[[verbund.session]]
name = "Agent Chat"
type = "chat"

[[verbund.session]]
name = "Status"
type = "status"
```

![Agent Chat and Status modules](docs/screenshots/04-chat-and-status.png)

*(Demo screenshot with synthetic messages and session data. Claude Code's local file format is observed rather than officially documented, so unknown or malformed lines are ignored safely.)*

## Usage per Provider and Subagents

![Usage per provider and subagent box](docs/screenshots/05-usage-and-subagents.png)

*(Demo screenshot with made-up numbers, tmux 3.8.)*

The `status` pane shows consumption for providers that a session in `bov` is using: Claude (several accounts), Cursor (read via `/usage` in a hidden window every 5 minutes), Codex (from its own session files, once it has recorded limits), Antigravity (`agy usage`) and local models. Helpers a session has called stay listed until that session is closed. Menu "Verbrauch immer anzeigen" (or `bov always <provider>`) pins a provider permanently.

**Swapping sessions:** click a pane and press `F2` (its name turns yellow), then click another pane and press `F2`: the two swap places (like `bov swap`). Cancel with `F2` in the marked pane or `Shift+F2` anywhere. Swapping works within one workspace only. If the border line is at the bottom (tmux below 3.7), clicking the title line works instead of `F2`.

A session with running Claude Code subagents shows `+N Unteragenten` in its border line; click it (or `Ctrl+b u`) for a read-only popup. With tmux 3.7+ the box sits top right and only the box is clickable. Older tmux puts the border line at the bottom and the whole line is clickable (a vertical divider counts for the pane to its left).

## Moving Running Sessions (`bov grab` & `adopt.py`)

`bov grab` lists open Claude Code sessions from `~/.claude/sessions` and brings selected ones into `bov`:

1. **Default mode (works everywhere):** Stops the old session cleanly with `SIGTERM` and resumes the same conversation inside `bov` via `claude --resume`.
2. **Live move without restarting (`adopt.py`, optional, Linux only):** Moves the running process straight into a `bov` pane without killing it and attaches the old terminal as a synced mirror of that pane. Closing the old terminal leaves the session running inside `bov`.

> [!WARNING]
> **Security note for `reptyr` + `gdb` (optional):**
> Moving a live process without restarting requires Linux `ptrace` capabilities:
> ```bash
> sudo apt install reptyr gdb
> sudo setcap cap_sys_ptrace=ep "$(readlink -f /usr/bin/reptyr)"
> sudo setcap cap_sys_ptrace=ep "$(readlink -f /usr/bin/gdb)"
> ```
> Giving `cap_sys_ptrace=ep` to `/usr/bin/gdb` bypasses Yama `ptrace_scope` restrictions for your user. Only enable this if you are comfortable with that trade-off on your machine. `adopt.py` also re-registers Bun/Node `epoll` file descriptors in memory, so re-check after major Claude Code updates. Without `reptyr`/`gdb`, `bov grab` automatically falls back to `claude --resume`.

## Lead Session Control (`bov send` / `bov read`)

If you want one session to coordinate others, you can configure a lead session in TOML or from outside `bov` using `bov lead`:

```toml
[control]
lead = "claude: api"
targets = ["claude: tests", "gemini: review"]   # optional allowlist
```

```bash
bov send "claude: tests" "Please run the auth test suite"
bov read "claude: tests" 40
```

Built-in safety checks (always active, no override flags):

1. Disabled by default unless `[control]` is set or `bov lead` is run from outside `bov`.
2. Verifies both the tmux socket/pane ID and the `/proc` ancestor process tree. Faking `TMUX`/`TMUX_PANE` env vars or recreating a pane with the same name does not grant access.
3. Prefixes every sent message with `[bov lead <name>] ` so the receiving agent knows it came from a peer session, not directly from the user.
4. Blocks confirmation-like text (`y`, `yes`, `ja`, `1`, `ok`, `Enter`, control characters, multi-line input) and refuses to send if the last 15 lines of the target pane look like a permission prompt (`Do you want to`, `(y/n)`, `Esc to cancel`, etc.).
5. Logs every allowed and rejected call (with escaped fields) to `~/.bov/control.log`.

See [docs/security.md](docs/security.md) for the exact boundaries of these checks.

## Configuration

Copy [bov.example.toml](bov.example.toml) (or [bov.beispiel.toml](bov.beispiel.toml)) to `./bov.toml` or `~/.bov/bov.toml`:

```toml
theme = "norton"   # ascii | norton
border = "top"     # auto | top | bottom: position of the name line (auto: depends on the tmux version)
status = true      # show live Claude session state in the status bar

[[verbund]]
name = "Backend"
layout = "quad"

[[verbund.session]]
name = "claude: api"
cmd = "claude --resume api"

[[verbund.session]]
name = "Agent Chat"
type = "chat"
```

Note: The TOML table keys are `[[verbund]]` and `[[verbund.session]]`.

## CLI Commands

| Command | Description |
|---|---|
| `bov` | Reattach if running, load `bov.toml` / `~/.bov/bov.toml`, or start interactive setup |
| `bov start [file.toml] [--detach]` | Start from a specific config file (optionally detached) |
| `bov grab` | Pick running Claude Code sessions and move or resume them into `bov` |
| `bov add [workspace] <name> <cmd>` | Add a session to the active workspace or a named one (created if missing) |
| `bov drop <name>` | Remove a session pane (stops the server when the last pane closes) |
| `bov layout [workspace] <grid>` | Switch snap-grid or tmux preset at runtime |
| `bov move <name> <workspace>` | Move a session to another workspace (created if missing) |
| `bov swap <a> <b>` | Swap two sessions |
| `bov theme [ascii\|norton]` | Show or switch the theme at runtime |
| `bov lead [<name> [targets...] \| --off]` | Show, set, or disable the lead session (only allowed outside `bov`) |
| `bov send <name> <text> [--no-enter]` | Send text to a target pane (only from the lead pane) |
| `bov read <name> [lines]` | Read the last `N` lines (1 to 500, default 40) of a target pane (lead only) |
| `bov status` | Print current Claude Code session status |
| `bov always [claude\|cursor\|codex\|agy\|lokal]` | Show or toggle providers that are always listed |
| `bov stop` | Stop the `bov` tmux server |
| `bov help` | Show command summary |

Environment variables:
- `BOV_SOCK`: custom tmux socket name (default: `bov`)
- `BOV_HOME`: custom state and log directory (default: `~/.bov`)

## Themes

| `norton` (double cyan/yellow borders) | `ascii` (plain ASCII borders) |
|---|---|
| ![norton theme](docs/screenshots/01-norton-workspace.png) | ![ascii theme](docs/screenshots/02-ascii-workspace.png) |

## Tests & Docs

Run the test suite (they run against a real isolated tmux server that cleans up afterwards):

```bash
python3 -m unittest discover -s tests
```

Additional docs:
- [docs/architecture.md](docs/architecture.md): modules, grid math, hooks, transcript parsing, `adopt.py`
- [docs/security.md](docs/security.md): lead-session checks, `adopt.py` trade-offs, threat boundaries
- [docs/prd.md](docs/prd.md): scope and future ideas
- [README.de.md](README.de.md): German documentation

## License

All Rights Reserved (Free to Use). See [LICENSE](LICENSE) for full terms.

You can download, install, and run `better-overview` for free for personal or internal use. Modifying, creating derivative works, redistributing, or publishing forks without written permission from the author is not allowed.
