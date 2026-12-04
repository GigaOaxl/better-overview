#!/usr/bin/env python3
"""Read-only pane modules for bov (chat and status)."""
from __future__ import annotations

import getpass
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import textwrap
import time
import tty
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

CLAUDE_HOME = Path.home() / ".claude"
LIMITS_CACHE_PATH = Path.home() / ".bov" / "limits.json"
DEFAULT_SOCKET_NAME = "bov"

TITLE_TAIL_BYTES = 300_000
CONTEXT_TAIL_BYTES = 400_000
STANDARD_CONTEXT_WINDOW = 200_000
EXTENDED_CONTEXT_WINDOW = 1_000_000
# Modelle der 5er-Reihe haben 1M, auch unterhalb von 200k Füllstand.
EXTENDED_MODEL_PATTERN = re.compile(r"claude-(?:opus|sonnet|haiku|fable)-5|\[1m\]")
TMUX_TIMEOUT_SECONDS = 3
USAGE_CMD_TIMEOUT_SECONDS = 60
LIMITS_CACHE_MAX_AGE_SECONDS = 300
LIMITS_REFRESH_COOLDOWN_SECONDS = 60
USAGE_WARNING_THRESHOLD = 80
USAGE_CRITICAL_THRESHOLD = 90

DEDUPE_WINDOW_SECONDS = 30
DEDUPE_HISTORY_LIMIT = 500
DEDUPE_TEXT_PREFIX_LEN = 80
CHAT_DEFAULT_HISTORY_LIMIT = 200
CHAT_ONCE_TAIL_LIMIT = 30
CHAT_PREVIEW_LINES = 3
CHAT_POLL_SECONDS = 2
CHAT_MIN_VIEWPORT_HEIGHT = 3
CHAT_MIN_WRAP_WIDTH = 30
CHAT_WRAP_MARGIN = 4

STATUS_POLL_SECONDS = 2
STATUS_MIN_HEIGHT = 5
STATUS_MAX_HEIGHT_RATIO = 0.4
STATUS_MIN_WIDTH = 42
STATUS_WIDTH_PADDING = 2

INCOMING_MESSAGE_PATTERN = re.compile(r"<cross-session-message ([^>]*)>\n?(.*?)\n?</cross-session-message>", re.DOTALL)
FROM_NAME_PATTERN = re.compile(r'from-name="([^"]*)"')
AUTO_SESSION_NAME_PATTERN = re.compile(rf"^{re.escape(getpass.getuser())}-[0-9a-f]+$")
AI_TITLE_PATTERN = re.compile(r'"aiTitle":"([^"]+)"')
ADOPTED_PID_PATTERN = re.compile(r"(?:adopt\.py|reptyr) (\d+)")
USAGE_LIMIT_PATTERN = re.compile(r"Current (session|week)[^:\n]*:\s*(\d+)% used(?: · resets ([^\n(]*))?")
CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f-\x9f]")
BODY_CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*m")

CHAT_SENDER_ANSI_COLORS = (36, 33, 35, 32, 34, 31)
USAGE_LABELS = (("session", "5h"), ("week", "Woche"))


class SessionStatusEnum(StrEnum):
    BUSY = "busy"
    IDLE = "idle"
    UNKNOWN = "?"


class ModuleTypeEnum(StrEnum):
    CHAT = "chat"
    STATUS = "status"


@dataclass(frozen=True)
class LiveSessionDto:
    session_uuid: str
    name: str
    status: str
    process_id: int

    @classmethod
    def from_session_file(cls, path: Path) -> LiveSessionDto | None:
        try:
            raw = json.loads(path.read_text())
            process_id = int(raw["pid"])
            if not Path(f"/proc/{process_id}").exists():
                return None
            raw_name = raw.get("name")
            resolved_name = raw_name if isinstance(raw_name, str) and raw_name else str(process_id)
            return cls(
                session_uuid=str(raw.get("sessionId", "")),
                name=resolved_name,
                status=str(raw.get("status", SessionStatusEnum.UNKNOWN)),
                process_id=process_id,
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None


@dataclass(frozen=True)
class LabelledSessionDto:
    session_uuid: str
    label: str
    status: str


class ChatMessageDto(NamedTuple):
    timestamp: str
    sender: str
    recipient: str
    body: str


@dataclass(frozen=True)
class StatusRenderDto:
    text: str
    line_count: int
    max_visible_width: int


@dataclass(frozen=True)
class PaneGeometryDto:
    pane_ref: str
    width: int
    height: int
    left: int
    top: int
    right: int
    bottom: int

    @classmethod
    def from_tmux_row(cls, line: str) -> PaneGeometryDto | None:
        parts = line.split()
        if len(parts) != 7:
            return None
        return cls(
            pane_ref=parts[0],
            width=int(parts[1]),
            height=int(parts[2]),
            left=int(parts[3]),
            top=int(parts[4]),
            right=int(parts[5]),
            bottom=int(parts[6]),
        )


@dataclass(frozen=True)
class PaneContextDto:
    window_ref: str
    window_width: int
    window_height: int
    is_zoomed: bool
    is_custom_layout: bool
    pane_name: str
    grid_width: int | None

    @classmethod
    def from_tmux_output(cls, raw_output: str) -> PaneContextDto | None:
        parts = raw_output.rstrip("\n").split("\t")
        if len(parts) < 7 or not parts[5]:
            return None
        raw_grid_width = parts[6]
        return cls(
            window_ref=parts[0],
            window_width=int(parts[1]),
            window_height=int(parts[2]),
            is_zoomed=parts[3] == "1",
            is_custom_layout=parts[4] == "1",
            pane_name=parts[5],
            grid_width=int(raw_grid_width) if raw_grid_width.isdigit() else None,
        )


def claude_homes() -> list[Path]:
    return _claude_homes(int(time.time() // STATUS_POLL_SECONDS))


@lru_cache(maxsize=1)  # sonst ps/tmux je Session und Zeichendurchlauf
def _claude_homes(_time_slot: int) -> list[Path]:
    """Standardordner plus weitere Konten: ~/.claude-*, CLAUDE_CONFIG_DIR dieser Umgebung und laufender Panes."""
    homes = [CLAUDE_HOME, *sorted(Path.home().glob(".claude-*"))]
    homes += [Path(value) for pid in map_pids_to_pane_names() if (value := read_config_dir(pid))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        homes.append(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    return [home for home in dict.fromkeys(homes) if home.is_dir()]


def read_config_dir(pid: int) -> str:
    try:
        environment = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return ""
    return next((item[18:].decode(errors="replace") for item in environment if item.startswith(b"CLAUDE_CONFIG_DIR=")), "")


def find_transcripts(session_uuid: str) -> list[Path]:
    return [path for home in claude_homes() for path in (home / "projects").glob(f"*/{session_uuid}.jsonl")]


def load_live_sessions() -> list[LiveSessionDto]:
    sessions: list[LiveSessionDto] = []
    for session_file in (path for home in claude_homes() for path in sorted((home / "sessions").glob("*.json"))):
        session = LiveSessionDto.from_session_file(session_file)
        if session is not None:
            sessions.append(session)
    return sessions


def read_session_title(session_uuid: str) -> str | None:
    for transcript_path in find_transcripts(session_uuid):
        try:
            with transcript_path.open("rb") as handle:
                handle.seek(max(0, transcript_path.stat().st_size - TITLE_TAIL_BYTES))
                matches = AI_TITLE_PATTERN.findall(handle.read().decode(errors="replace"))
            return matches[-1] if matches else None
        except OSError:
            continue
    return None


def resolve_socket_name() -> str:
    if os.environ.get("BOV_SOCK"):
        return os.environ["BOV_SOCK"]
    tmux_socket = os.environ.get("TMUX", "").split(",")[0]
    return os.path.basename(tmux_socket) if tmux_socket else DEFAULT_SOCKET_NAME


def map_pids_to_pane_names() -> dict[int, str]:
    try:
        panes_output = subprocess.run(
            ["tmux", "-L", resolve_socket_name(), "list-panes", "-a", "-F", "#{pane_pid} #{@bov_name}"],
            capture_output=True,
            text=True,
            timeout=TMUX_TIMEOUT_SECONDS,
        ).stdout
        ps_output = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,args="],
            capture_output=True,
            text=True,
            timeout=TMUX_TIMEOUT_SECONDS,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}

    children_by_ppid: dict[int, list[int]] = {}
    cmdline_by_pid: dict[int, str] = {}
    for line in ps_output.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        pid = int(parts[0])
        ppid = int(parts[1])
        children_by_ppid.setdefault(ppid, []).append(pid)
        cmdline_by_pid[pid] = parts[2] if len(parts) == 3 else ""

    pane_name_by_pid: dict[int, str] = {}
    for line in panes_output.splitlines():
        raw_pane_pid, _, pane_name = line.partition(" ")
        if not raw_pane_pid.isdigit():
            continue
        stack = [int(raw_pane_pid)]
        while stack:
            current_pid = stack.pop()
            stack.extend(children_by_ppid.get(current_pid, []))
            pane_name_by_pid.setdefault(current_pid, pane_name)
            adopted_match = ADOPTED_PID_PATTERN.search(cmdline_by_pid.get(current_pid, ""))
            if adopted_match is not None:
                pane_name_by_pid.setdefault(int(adopted_match.group(1)), pane_name)
    return pane_name_by_pid


def refresh_limits(cache_path: Path = LIMITS_CACHE_PATH, config_dir: str = "") -> None:
    # `claude -p /usage` queries account quota locally without consuming a model turn.
    environment = {**os.environ, "CLAUDE_CONFIG_DIR": config_dir} if config_dir else None
    output = subprocess.run(
        ["claude", "-p", "/usage", "--no-session-persistence"],
        capture_output=True,
        text=True,
        timeout=USAGE_CMD_TIMEOUT_SECONDS,
        cwd=str(cache_path.parent),
        env=environment,
    ).stdout
    parsed = {
        key: [int(percent), (reset_hint or "").strip()]
        for key, percent, reset_hint in USAGE_LIMIT_PATTERN.findall(output)
    }
    if parsed:
        cache_path.parent.mkdir(exist_ok=True)
        cache_path.write_text(json.dumps({"t": time.time(), **parsed}))


def read_cached(cache_path: Path, refresh_command: list[str], max_age_seconds: int = LIMITS_CACHE_MAX_AGE_SECONDS) -> dict:
    """Cache sofort liefern, veraltete Werte im Hintergrund erneuern (höchstens einmal je Abkühlzeit)."""
    try:
        cached = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        cached = {}

    if time.time() - cached.get("t", 0) > max_age_seconds:
        lock_path = cache_path.with_suffix(".lock")
        try:
            if time.time() - lock_path.stat().st_mtime < LIMITS_REFRESH_COOLDOWN_SECONDS:
                return cached
        except OSError:
            pass
        cache_path.parent.mkdir(exist_ok=True)
        lock_path.touch()
        subprocess.Popen(
            [sys.executable, *refresh_command],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return cached


def read_cached_limits(cache_path: Path = LIMITS_CACHE_PATH, config_dir: str = "") -> dict:
    return read_cached(cache_path, [__file__, "refresh", str(cache_path), config_dir])


def format_limit_line(limits_data: dict, use_color: bool = False) -> str:
    def format_percent(percent: int) -> str:
        if not use_color:
            return f"{percent}%"
        ansi_code = 31 if percent >= USAGE_CRITICAL_THRESHOLD else 33 if percent >= USAGE_WARNING_THRESHOLD else 32
        return f"\033[{ansi_code}m{percent}%\033[0m"

    parts = [f"{label} {format_percent(limits_data[key][0])}" for key, label in USAGE_LABELS if key in limits_data]
    return " · ".join(parts)


def context_window(model: str, total_tokens: int) -> int:
    is_extended = bool(EXTENDED_MODEL_PATTERN.search(model)) or total_tokens > STANDARD_CONTEXT_WINDOW
    return EXTENDED_CONTEXT_WINDOW if is_extended else STANDARD_CONTEXT_WINDOW


def read_context_usage_percent(session_uuid: str) -> int | None:
    for transcript_path in find_transcripts(session_uuid):
        try:
            with transcript_path.open("rb") as handle:
                handle.seek(max(0, transcript_path.stat().st_size - CONTEXT_TAIL_BYTES))
                lines = handle.read().decode(errors="replace").splitlines()
        except OSError:
            continue

        for line in reversed(lines):
            if '"usage"' not in line or '"type":"assistant"' not in line:
                continue
            try:
                usage = json.loads(line)["message"]["usage"]
                total_tokens = sum(
                    int(usage.get(field) or 0)
                    for field in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
                )
            except (ValueError, KeyError, TypeError):
                continue
            window_size = context_window(str(json.loads(line)["message"].get("model", "")), total_tokens)
            return min(100, round(100 * total_tokens / window_size))
    return None


def load_labelled_sessions(include_external_tag: bool = False) -> list[LabelledSessionDto]:
    pane_by_pid = map_pids_to_pane_names()
    raw_rows: list[LabelledSessionDto] = []

    for session in load_live_sessions():
        if session.process_id in pane_by_pid:
            label = pane_by_pid[session.process_id]
        else:
            base_label = (read_session_title(session.session_uuid) or "unbenannt") if AUTO_SESSION_NAME_PATTERN.match(session.name) else session.name
            label = f"{base_label} · extern" if include_external_tag else base_label
        raw_rows.append(LabelledSessionDto(session_uuid=session.session_uuid, label=label, status=session.status))

    label_counts: dict[str, int] = {}
    for row in raw_rows:
        label_counts[row.label] = label_counts.get(row.label, 0) + 1

    return [
        LabelledSessionDto(
            session_uuid=row.session_uuid,
            label=f"{row.label} ·{row.session_uuid[:4]}" if label_counts[row.label] > 1 else row.label,
            status=row.status,
        )
        for row in raw_rows
    ]


def message_epoch_seconds(message: ChatMessageDto) -> float:
    return datetime.fromisoformat(message.timestamp.replace("Z", "+00:00")).timestamp()


def _parse_transcript_line(line: str, session_names: dict[str, str]) -> ChatMessageDto | None:
    if "cross-session-message" not in line and '"SendMessage"' not in line:
        return None
    try:
        payload = json.loads(line)
    except ValueError:
        return None
    timestamp = payload.get("timestamp")
    if not timestamp:
        return None

    raw_session_uuid = str(payload.get("sessionId", "?"))
    local_name = session_names.get(raw_session_uuid, raw_session_uuid[:8])

    if payload.get("type") == "queue-operation" and payload.get("operation") == "enqueue":
        match = INCOMING_MESSAGE_PATTERN.search(str(payload.get("content", "")))
        if match is None:
            return None
        sender_match = FROM_NAME_PATTERN.search(match.group(1))
        sender = sender_match.group(1) if sender_match is not None else "?"
        return ChatMessageDto(timestamp=timestamp, sender=sender, recipient=local_name, body=match.group(2).strip())

    content_blocks = (payload.get("message") or {}).get("content")
    if not isinstance(content_blocks, list):
        return None
    for block_item in content_blocks:
        if isinstance(block_item, dict) and block_item.get("type") == "tool_use" and block_item.get("name") == "SendMessage":
            tool_input = block_item.get("input") or {}
            return ChatMessageDto(
                timestamp=timestamp,
                sender=local_name,
                recipient=str(tool_input.get("to", "?")),
                body=str(tool_input.get("message", "")).strip(),
            )
    return None


def parse(line: str, session_names: dict[str, str]) -> ChatMessageDto | None:
    try:
        parsed = _parse_transcript_line(line, session_names)
        if parsed is None:
            return None
        message_epoch_seconds(parsed)
        format_message_preview(parsed)
        return ChatMessageDto(
            timestamp=parsed.timestamp,
            sender=CONTROL_CHARS_PATTERN.sub("", parsed.sender),
            recipient=CONTROL_CHARS_PATTERN.sub("", parsed.recipient),
            body=BODY_CONTROL_CHARS_PATTERN.sub(" ", parsed.body),
        )
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError, OSError):
        return None


def is_duplicate_message(candidate: ChatMessageDto, existing: ChatMessageDto, known_names: set[str]) -> bool:
    # Recipient must match only when both sides resolve to known names, so broadcasts stay separate.
    recipient_matches = (
        candidate.recipient == existing.recipient
        or not (candidate.recipient in known_names and existing.recipient in known_names)
    )
    return (
        candidate.sender == existing.sender
        and candidate.body[:DEDUPE_TEXT_PREFIX_LEN] == existing.body[:DEDUPE_TEXT_PREFIX_LEN]
        and abs(message_epoch_seconds(candidate) - message_epoch_seconds(existing)) < DEDUPE_WINDOW_SECONDS
        and recipient_matches
    )


class ChatFeed:
    def __init__(self) -> None:
        self.file_offsets: dict[Path, int] = {}
        self.seen_messages: list[ChatMessageDto] = []

    def poll_new_messages(self) -> list[ChatMessageDto]:
        session_names = {session.session_uuid: session.name for session in load_live_sessions()}
        known_names = set(session_names.values())
        collected: list[ChatMessageDto] = []

        for transcript_path in (path for home in claude_homes() for path in (home / "projects").glob("*/*.jsonl")):
            try:
                file_size = transcript_path.stat().st_size
                previous_offset = self.file_offsets.get(transcript_path, 0)
                if file_size <= previous_offset:
                    continue
                with transcript_path.open("rb") as handle:
                    handle.seek(previous_offset)
                    chunk = handle.read(file_size - previous_offset)
                self.file_offsets[transcript_path] = file_size
            except OSError:
                continue

            for line in chunk.decode("utf-8", "replace").splitlines():
                message = parse(line, session_names)
                if message is not None and not any(
                    is_duplicate_message(message, prev, known_names) for prev in self.seen_messages
                ):
                    self.seen_messages = self.seen_messages[-DEDUPE_HISTORY_LIMIT:] + [message]
                    collected.append(message)

        return sorted(collected)


def render_chat_block(message: ChatMessageDto, is_expanded: bool, is_selected: bool, use_color: bool) -> list[str]:
    local_time = datetime.fromisoformat(message.timestamp.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    color_code = CHAT_SENDER_ANSI_COLORS[sum(map(ord, message.sender)) % len(CHAT_SENDER_ANSI_COLORS)]

    def paint(text: str, ansi_style: str | int) -> str:
        return f"\033[{ansi_style}m{text}\033[0m" if use_color else text

    wrap_width = max(CHAT_MIN_WRAP_WIDTH, shutil.get_terminal_size().columns - CHAT_WRAP_MARGIN)
    if is_expanded:
        wrapped_body = [
            wrapped
            for paragraph in message.body.split("\n")
            for wrapped in (textwrap.wrap(paragraph, wrap_width) or [""])
        ]
    else:
        wrapped_body = textwrap.wrap(" ".join(message.body.split()), wrap_width) or ["(leer)"]

    hidden_line_count = len(wrapped_body) - CHAT_PREVIEW_LINES if not is_expanded and len(wrapped_body) > CHAT_PREVIEW_LINES else 0
    visible_lines = wrapped_body[:CHAT_PREVIEW_LINES] if hidden_line_count else wrapped_body

    border_bar = paint("│", color_code)
    cursor_prefix = "▶ " if is_selected else "  "
    rendered = [cursor_prefix + paint(f"{local_time}  {message.sender} -> {message.recipient}", f"1;{color_code}")]
    rendered.extend(f"{border_bar} {line}" for line in visible_lines)
    if hidden_line_count:
        rendered.append(f"{border_bar} " + paint(f"▸ +{hidden_line_count} Zeilen (Enter: aufklappen)", "2"))
    return rendered


def format_message_preview(message: ChatMessageDto) -> str:
    return "\n".join(render_chat_block(message, False, False, sys.stdout.isatty())) + "\n"


def run_chat_module(is_once: bool, history_limit: int = CHAT_DEFAULT_HISTORY_LIMIT) -> None:
    feed = ChatFeed()
    if is_once or not (sys.stdin.isatty() and sys.stdout.isatty()):
        recent = feed.poll_new_messages()[-CHAT_ONCE_TAIL_LIMIT:]
        output = "\n".join(format_message_preview(msg) for msg in recent) if recent else "(noch keine Nachrichten zwischen Sessions)"
        print(output, flush=True)
        return

    stdin_fd = sys.stdin.fileno()
    saved_termios = termios.tcgetattr(stdin_fd)
    messages: list[ChatMessageDto] = []
    selected_index = 0
    viewport_end_index = 0
    expanded_messages: set[ChatMessageDto] = set()
    is_all_expanded = False
    is_dirty = True

    def mark_dirty(_signum: int, _frame: object) -> None:
        nonlocal is_dirty
        is_dirty = True

    signal.signal(signal.SIGWINCH, mark_dirty)

    def render_viewport() -> None:
        nonlocal viewport_end_index
        viewport_height = max(CHAT_MIN_VIEWPORT_HEIGHT, shutil.get_terminal_size().lines - 1)

        def block_at(index: int) -> list[str]:
            msg = messages[index]
            return render_chat_block(msg, is_all_expanded or msg in expanded_messages, index == selected_index, True) + [""]

        viewport_end_index = max(viewport_end_index, selected_index)
        visible_lines: list[str] = []
        for _ in range(2):
            visible_lines = []
            cursor = viewport_end_index
            while cursor >= 0 and len(visible_lines) + len(block_at(cursor)) <= viewport_height:
                visible_lines = block_at(cursor) + visible_lines
                cursor -= 1
            if selected_index > cursor:
                break
            viewport_end_index = selected_index

        visible_lines = visible_lines or block_at(viewport_end_index)[-viewport_height:]
        footer = f"\033[{viewport_height + 1};1H\033[2m↑↓ wählen · Enter auf-/zuklappen · e alle · q Ende\033[0m"
        sys.stdout.write("\033[H\033[2J" + "\n".join(visible_lines[-viewport_height:]) + footer)
        sys.stdout.flush()

    sys.stdout.write("\033[?1049h\033[?25l")
    tty.setcbreak(stdin_fd)
    try:
        while True:
            incoming = feed.poll_new_messages()
            if incoming:
                is_following_tail = selected_index >= len(messages) - 1
                dropped_count = max(0, len(messages) + len(incoming) - history_limit)
                messages = (messages + incoming)[-history_limit:]
                selected_index = len(messages) - 1 if is_following_tail else max(0, selected_index - dropped_count)
                viewport_end_index = selected_index if is_following_tail else max(0, viewport_end_index - dropped_count)
                is_dirty = True

            if is_dirty:
                if messages:
                    render_viewport()
                else:
                    sys.stdout.write("\033[H\033[2J(noch keine Nachrichten zwischen Sessions)")
                    sys.stdout.flush()
                is_dirty = False

            if select.select([stdin_fd], [], [], CHAT_POLL_SECONDS)[0]:
                key = os.read(stdin_fd, 8)
                message_count = len(messages)
                if key in (b"\x1b[A", b"\x1bOA", b"k"):
                    selected_index = max(0, selected_index - 1)
                elif key in (b"\x1b[B", b"\x1bOB", b"j"):
                    selected_index = min(max(0, message_count - 1), selected_index + 1)
                elif key in (b"\r", b"\n", b" ") and message_count:
                    expanded_messages ^= {messages[selected_index]}
                elif key == b"e":
                    is_all_expanded = not is_all_expanded
                elif key == b"q":
                    return
                is_dirty = True
    finally:
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, saved_termios)
        sys.stdout.write("\033[?25h\033[?1049l")


def render_status_view(use_color: bool = False, width: int = STATUS_MIN_WIDTH) -> StatusRenderDto:
    import subagents  # lokal: beide importieren modules
    import usage

    rows = load_labelled_sessions(include_external_tag=True)
    usage_text = usage.render(usage.collect(usage.detect_uses(), usage.read_always()), width, use_color)
    agents = subagents.subagents_by_pane_name()
    separator = "─" * (STATUS_MIN_WIDTH - 2)
    header = (usage_text + f"\n{separator}\n" if usage_text else "") + "● busy · ○ idle · % Kontext\n\n"

    def format_row(row: LabelledSessionDto) -> str:
        percent = read_context_usage_percent(row.session_uuid)
        context = "   - " if percent is None else f"{percent:3d}% "
        badge = subagents.badge_text(len(agents.get(row.label, [])))
        if badge and use_color:
            badge = f"\033[90m{badge}\033[0m"
        mark = "●" if row.status == SessionStatusEnum.BUSY else "○"
        return f"{mark} {row.status:5} {context} {row.label}" + (f"  {badge}" if badge else "")

    sorted_rows = sorted(rows, key=lambda row: row.status != SessionStatusEnum.BUSY)
    body = "\n".join(map(format_row, sorted_rows)) or "keine Sessions"

    full_text = header + body
    max_width = max((len(ANSI_ESCAPE_PATTERN.sub("", line)) for line in full_text.splitlines()), default=0)
    return StatusRenderDto(text=full_text, line_count=full_text.count("\n") + 1, max_visible_width=max_width)


def available_width(pane_ref: str) -> int:
    """Breite laut Raster, nicht die selbst geschrumpfte: sonst kämen Balken nie zurück."""
    if pane_ref:
        result = subprocess.run(
            ["tmux", "-L", resolve_socket_name(), "display-message", "-p", "-t", pane_ref, "#{@bov_grid_w} #{pane_width}"],
            capture_output=True, text=True, timeout=TMUX_TIMEOUT_SECONDS,
        ).stdout.split()
        if result and result[0].isdigit():
            return int(result[0])
    return shutil.get_terminal_size().columns


def fit_status_pane(
    pane_ref: str,
    line_count: int,
    max_visible_width: int,
    socket_name: str | None = None,
    is_forced: bool = False,
) -> None:
    resolved_socket = socket_name or resolve_socket_name()

    def run_tmux(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-L", resolved_socket, *args],
            capture_output=True,
            text=True,
            timeout=TMUX_TIMEOUT_SECONDS,
        )

    try:
        info = run_tmux(
            "display-message",
            "-p",
            "-t",
            pane_ref,
            "#{window_id}\t#{window_width}\t#{window_height}\t#{window_zoomed_flag}\t#{@bov_custom}\t#{@bov_name}\t#{@bov_grid_w}",
        )
    except (OSError, subprocess.SubprocessError):
        return
    if info.returncode or not info.stdout.strip():
        return

    pane_ctx = PaneContextDto.from_tmux_output(info.stdout)
    if pane_ctx is None:
        return
    if not is_forced and (pane_ctx.is_zoomed or pane_ctx.is_custom_layout):
        return

    panes_result = run_tmux(
        "list-panes",
        "-t",
        pane_ctx.window_ref,
        "-F",
        "#{pane_id} #{pane_width} #{pane_height} #{pane_left} #{pane_top} #{pane_right} #{pane_bottom}",
    )
    if panes_result.returncode:
        return

    geometries = [
        geom for line in panes_result.stdout.splitlines() if (geom := PaneGeometryDto.from_tmux_row(line)) is not None
    ]
    if len(geometries) <= 1:
        return

    current_pane = next((geom for geom in geometries if geom.pane_ref == pane_ref), None)
    if current_pane is None:
        return

    has_vertical_neighbor = any(
        other.pane_ref != pane_ref and not (other.right < current_pane.left or other.left > current_pane.right)
        for other in geometries
    )

    if has_vertical_neighbor:
        max_allowed_height = max(STATUS_MIN_HEIGHT, int(pane_ctx.window_height * STATUS_MAX_HEIGHT_RATIO))
        target_size = max(STATUS_MIN_HEIGHT, min(line_count + 1, max_allowed_height))
        if target_size == current_pane.height:
            return
        resize_flag = "-y"
    else:
        grid_width = pane_ctx.grid_width if pane_ctx.grid_width is not None else current_pane.width
        if pane_ctx.grid_width is None:
            run_tmux("set-option", "-p", "-t", pane_ref, "@bov_grid_w", str(current_pane.width))
        target_size = min(grid_width, max(STATUS_MIN_WIDTH, max_visible_width + STATUS_WIDTH_PADDING))
        if target_size == current_pane.width:
            return
        resize_flag = "-x"

    # Toggle @bov_auto so after-resize-pane does not misclassify auto-fitting as a manual drag.
    run_tmux(
        "set-option", "-w", "-t", pane_ctx.window_ref, "@bov_auto", "1", ";",
        "resize-pane", "-t", pane_ref, resize_flag, str(target_size), ";",
        "set-option", "-w", "-t", pane_ctx.window_ref, "@bov_auto", "0",
    )


def run_status_module(is_once: bool) -> None:
    import subagents

    last_dimensions: tuple[int, int] | None = None
    pane_ref = os.environ.get("TMUX_PANE", "")
    while True:
        rendered = render_status_view(sys.stdout.isatty(), available_width(pane_ref))
        current_dimensions = (rendered.line_count, rendered.max_visible_width)
        if not is_once and pane_ref and current_dimensions != last_dimensions:
            fit_status_pane(pane_ref, rendered.line_count, rendered.max_visible_width)
            last_dimensions = current_dimensions
        print("\033[2J\033[H" + rendered.text, end="", flush=True)
        if is_once:
            print()
            return
        subagents.update_badges()
        time.sleep(STATUS_POLL_SECONDS)


if __name__ == "__main__":
    module_arg = (sys.argv[1:2] or [""])[0]
    is_once_flag = "--once" in sys.argv
    if module_arg == "refresh":
        sys.exit(refresh_limits(Path(sys.argv[2]), sys.argv[3]) if len(sys.argv) == 4 else refresh_limits())
    if module_arg == ModuleTypeEnum.CHAT:
        run_chat_module(is_once_flag)
    elif module_arg == ModuleTypeEnum.STATUS:
        run_status_module(is_once_flag)
    else:
        sys.exit("modules: chat | status")
