#!/usr/bin/env python3
"""Aktive Unteragenten je Pane: Zähler für die Rahmenzeile und Nur-Lese-Popup."""
from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import sys
import termios
import textwrap
import time
import tty
from pathlib import Path
from typing import NamedTuple

import modules

# ponytail: ohne "finished" und länger still = verwaist (abgebrochene Session). Hochsetzen, falls lange Werkzeugläufe verschwinden.
STALE_SECONDS = 1800
TRANSCRIPT_TAIL_BYTES = 200_000


class Subagent(NamedTuple):
    description: str
    model: str
    transcript: Path


def clean(text: object) -> str:
    return modules.CONTROL_CHARS_PATTERN.sub(" ", str(text))


def active_subagents(session_uuid: str) -> list[Subagent]:
    found: list[Subagent] = []
    for home in modules.claude_homes():
        for meta_path in sorted((home / "projects").glob(f"*/{session_uuid}/subagents/*.meta.json")):
            transcript = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".jsonl")
            try:
                meta = json.loads(meta_path.read_text())
                age = time.time() - transcript.stat().st_mtime
                if meta.get("finished") is True or age > STALE_SECONDS:
                    continue
                found.append(Subagent(clean(meta.get("description") or "ohne Beschreibung"), clean(meta.get("model") or "?"), transcript))
            except (OSError, ValueError, AttributeError):
                continue
    return found


def subagents_by_pane_name() -> dict[str, list[Subagent]]:
    pane_by_pid = modules.map_pids_to_pane_names()
    result: dict[str, list[Subagent]] = {}
    for session in modules.load_live_sessions():
        name = pane_by_pid.get(session.process_id)
        if name:
            result.setdefault(name, []).extend(active_subagents(session.session_uuid))
    return result


def badge_text(count: int) -> str:
    return f"+{count} Unteragent{'' if count == 1 else 'en'}" if count else ""


def update_badges() -> None:
    def run_tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-L", modules.resolve_socket_name(), *args], capture_output=True, text=True, timeout=5).stdout

    found = subagents_by_pane_name()
    for line in run_tmux("list-panes", "-a", "-F", "#{pane_id}\t#{@bov_sub}\t#{@bov_name}").splitlines():
        pane, current, name = line.split("\t", 2)
        wanted = badge_text(len(found.get(name, [])))
        if wanted != current:
            run_tmux("set-option", "-p", "-t", pane, "@bov_sub", wanted)


def transcript_lines(path: Path, width: int) -> list[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - TRANSCRIPT_TAIL_BYTES))
            raw_lines = handle.read().decode(errors="replace").splitlines()
    except OSError:
        return ["Verlauf nicht lesbar"]
    output: list[str] = []
    for raw in raw_lines:
        try:
            entry = json.loads(raw)
            if entry.get("type") != "assistant":
                continue
            for block in entry["message"]["content"]:
                if block.get("type") == "text":
                    output.extend(textwrap.wrap(clean(block["text"]), width) or [""])
                elif block.get("type") == "tool_use":
                    inputs = block.get("input") or {}
                    hint = next((inputs[key] for key in ("description", "file_path", "pattern", "command", "query", "url") if inputs.get(key)), "")
                    output.append(clean(f"→ {block.get('name')} {hint}")[:width])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return output


def render_popup(agents: list[Subagent], selected: int, is_open: bool, width: int, height: int) -> str:
    if not agents:
        return "Keine Unteragenten aktiv.\n\nEsc = zu"
    if is_open:
        agent = agents[selected]
        body = transcript_lines(agent.transcript, width - 1)[-(height - 3):]
        return "\n".join([f"▶ {agent.description}  [{agent.model}]"[:width], "─" * (width - 1), *body, "Esc = zurück"])
    lines: list[str] = []
    for index, agent in enumerate(agents):
        last = (transcript_lines(agent.transcript, width - 5) or ["startet…"])[-1]
        lines.append(f"{'▶' if index == selected else ' '} {agent.description}  [{agent.model}]"[:width])
        lines.append(f"    {last}"[:width])
    visible = max(2, height - 2)
    start = max(0, min(selected * 2, len(lines) - visible))
    return "\n".join([*lines[start:start + visible], "", "↑/↓ wählen · Enter = Verlauf · Esc = zu"])


def run_popup(pane_name: str) -> None:
    descriptor = sys.stdin.fileno()
    saved = termios.tcgetattr(descriptor)
    selected, is_open, opened = 0, False, None
    try:
        tty.setcbreak(descriptor)
        while True:
            agents = subagents_by_pane_name().get(pane_name, [])
            if is_open:  # offenen Verlauf behalten, auch wenn der Unteragent fertig wird
                match = next((i for i, agent in enumerate(agents) if agent.transcript == opened.transcript), None)
                if match is None:
                    agents, selected = [opened, *agents], 0
                else:
                    selected = match
            selected = max(0, min(selected, len(agents) - 1))
            size = shutil.get_terminal_size()
            print("\033[2J\033[H" + render_popup(agents, selected, is_open, size.columns, size.lines), end="", flush=True)
            if not select.select([descriptor], [], [], 1.0)[0]:
                continue
            key = os.read(descriptor, 16)
            if key in (b"\x1b", b"q"):
                if not is_open:
                    return
                is_open = False
            elif key in (b"\x1b[A", b"k"):
                selected -= 1
            elif key in (b"\x1b[B", b"j"):
                selected += 1
            elif key in (b"\r", b"\n") and agents:
                is_open, opened = True, agents[selected]
    finally:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)


if __name__ == "__main__":
    if sys.argv[1:2] == ["view"] and len(sys.argv) == 3:
        name = subprocess.run(
            ["tmux", "-L", modules.resolve_socket_name(), "display-message", "-p", "-t", sys.argv[2], "#{@bov_name}"],
            capture_output=True, text=True,
        ).stdout.strip()
        run_popup(name)
    else:
        update_badges()
