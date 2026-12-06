# Product Overview & Roadmap

## Problem

Running multiple AI CLI sessions (Claude Code, Gemini CLI, Codex, test runners, shells) in separate terminal tabs makes it hard to keep track of which sessions are busy, idle, or waiting for input.

## Goal

Group selected CLI sessions into thematic workspaces inside a single terminal, keep every session directly interactive without wrapping its I/O, and provide lightweight status/chat views plus optional lead-session control.

## Current Scope (v0.3.0)

- Isolated tmux orchestration (`bov.py`): dedicated tmux server (`tmux -L bov`), TOML configuration (`[[verbund]]` / `[[verbund.session]]`), interactive setup prompt, mouse support, F1/click menu, swapping sessions via F2 (mark/swap, Shift+F2 cancels), configurable name-line position (`border`).
- Snap-Grids (`grids.py`): 11 named grids (`full`, `half`, `left-wide`, `right-wide`, `thirds`, `center`, `main-left`, `main-right`, `quad`, `sixer`, `nine`) plus tmux presets, automatic relayout, and preservation of manually dragged pane borders.
- Themes: `norton` and `ascii`, switchable at runtime (`bov theme`).
- Read-only modules (`modules.py`):
  - `status`: live Claude Code session states (`busy`/`idle`), context fill %, workspace labels, usage per provider (Claude with several accounts, Cursor, Codex, agy, local models), auto-fitting pane size.
  - Subagents: `+N Unteragenten` box per session with a read-only popup.
  - `chat`: incremental, deduplicated cross-session agent chat log with expand/collapse navigation.
- Session grabbing (`bov grab` & `adopt.py`): interactive picker for running Claude Code sessions with `claude --resume` fallback and optional Linux live adoption with mirrored original terminal.
- Lead session control (`control.py`): opt-in `bov send`/`read`/`lead` with `/proc` process-tree check, pane-ID binding, permission-prompt filtering, and escaped audit logging.
- Test suite: 63 tests, most of them running against a real isolated tmux server.

## Planned / Ideas

- macOS support: replace Linux `/proc` lookups with POSIX `ps` fallbacks so `bov` runs natively on macOS alongside Linux and WSL2.
- Windows without WSL2: explore non-tmux multiplexing backends (such as WezTerm CLI or native ConPTY).
- Additional themes and per-workspace theme overrides.
- Chat adapters for other AI CLIs besides Claude Code.
- Steering subagents from the popup.
- Optional English/German switch (`BOV_LANG=en|de`) for CLI prompts and menus.
