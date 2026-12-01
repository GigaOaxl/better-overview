"""Lead-session access control, permission-prompt filtering, and audit logging."""
from __future__ import annotations

import contextlib
import fcntl
import os
import re
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

PROMPT_PATTERN = re.compile(
    r"\(y/n\)|\[y/n\]|do you want to|allow (this|once|always)|don't ask again|esc to cancel|❯\s*1\.|\bapprove\b",
    re.IGNORECASE,
)
CONFIRMATION_PATTERN = re.compile(
    r"^(y|yes|yy|n|no|j|ja|nein|ok|okay|1|2|3|a|enter|esc|escape)$",
    re.IGNORECASE,
)
POLITE_CONFIRM_PATTERN = re.compile(r"(y|yes|j|ja)+\s*(please|bitte)?")
DECORATED_CONFIRM_PATTERN = re.compile(r"[\s\W]*(y|yes|j|ja|1|ok)[\s\W]*", re.IGNORECASE)

MAX_MESSAGE_LENGTH = 2000
MAX_LOG_DETAIL_LENGTH = 200
PROMPT_SCAN_TAIL_LINES = 15
MIN_READ_LINES = 1
MAX_READ_LINES = 500
ASCII_SPACE_CODE = 32
C1_CTRL_START = 0x7F
C1_CTRL_END = 0x9F
DISALLOWED_UNICODE_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})
ROOT_PROCESS_ID = 1


@dataclass(frozen=True)
class GateGrantDto:
    lead_name: str
    target_pane_ref: str


def state_dir() -> Path:
    directory = Path(os.environ.get("BOV_HOME", Path.home() / ".bov"))
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def ancestor_process_ids() -> set[int]:
    process_ids: set[int] = set()
    current_pid = os.getpid()
    while current_pid > ROOT_PROCESS_ID:
        process_ids.add(current_pid)
        try:
            stat_text = Path(f"/proc/{current_pid}/stat").read_text()
            current_pid = int(stat_text.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return process_ids


def is_inside_server_process_tree(run_tmux: Callable[..., str]) -> bool:
    pane_pids = {int(raw_pid) for raw_pid in run_tmux("list-panes", "-a", "-F", "#{pane_pid}").split()}
    return bool(ancestor_process_ids() & pane_pids)


@contextlib.contextmanager
def state_lock() -> Iterator[None]:
    with (state_dir() / "lock").open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield


def normalize_for_confirmation_check(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(char for char in normalized if unicodedata.category(char)[0] in ("L", "N")).lower()


def has_disallowed_control_chars(text: str) -> bool:
    for char in text:
        code = ord(char)
        if code < ASCII_SPACE_CODE or C1_CTRL_START <= code <= C1_CTRL_END:
            return True
        if unicodedata.category(char) in DISALLOWED_UNICODE_CATEGORIES:
            return True
    return False


def log(action: str, lead_name: str, target_name: str, detail: str, result: str) -> None:
    # repr() escapes control chars and newlines so callers cannot forge log lines.
    timestamp = time.strftime("%F %T")
    entry = f"{timestamp}\t{action!r}\t{lead_name!r}\t{target_name!r}\t{result!r}\t{detail[:MAX_LOG_DETAIL_LENGTH]!r}\n"
    with (state_dir() / "control.log").open("a") as log_file:
        log_file.write(entry)


def check_text(text: str) -> str | None:
    if not text.strip():
        return "leerer Text"
    if len(text) > MAX_MESSAGE_LENGTH:
        return f"Text zu lang (max. {MAX_MESSAGE_LENGTH} Zeichen)"
    if has_disallowed_control_chars(text):
        return "Steuerzeichen/mehrere Zeilen nicht erlaubt"

    normalized = normalize_for_confirmation_check(text)
    if (
        CONFIRMATION_PATTERN.match(normalized)
        or POLITE_CONFIRM_PATTERN.fullmatch(normalized or "-")
        or DECORATED_CONFIRM_PATTERN.fullmatch(text)
    ):
        return "bestätigungsartige Antwort ('y', 'yes', '1', ...) nicht erlaubt: Berechtigungen bestätigt nur der Mensch"
    return None


def looks_like_prompt(screen_text: str) -> bool:
    tail = "\n".join(screen_text.splitlines()[-PROMPT_SCAN_TAIL_LINES:])
    return bool(PROMPT_PATTERN.search(tail))


def resolve_caller_pane_name(run_tmux: Callable[..., str], socket_name: str) -> str | None:
    tmux_env = os.environ.get("TMUX", "")
    pane_ref = os.environ.get("TMUX_PANE", "")
    if not pane_ref or os.path.basename(tmux_env.split(",")[0]) != socket_name:
        return None

    raw_pane_pid = run_tmux("display-message", "-p", "-t", pane_ref, "#{pane_pid}")
    pane_pid = int(raw_pane_pid) if raw_pane_pid.isdigit() else 0
    if pane_pid not in ancestor_process_ids():
        return None
    return run_tmux("display-message", "-p", "-t", pane_ref, "#{@bov_name}") or None


def authorize_control_action(
    run_tmux: Callable[..., str],
    socket_name: str,
    action: str,
    target_name: str,
    find_pane_ref: Callable[[str], str],
    detail: str = "",
) -> GateGrantDto | str:
    lead_name = run_tmux("show-options", "-gqv", "@bov_lead")
    caller_name = resolve_caller_pane_name(run_tmux, socket_name)

    def reject(reason: str) -> str:
        log(action, caller_name or "?", target_name, detail, f"abgelehnt: {reason}")
        return reason

    if not lead_name:
        return reject('keine Haupt-Session konfiguriert ([control] lead = "...")')

    expected_lead_pane_ref = run_tmux("show-options", "-gqv", "@bov_lead_pane")
    caller_pane_ref = os.environ.get("TMUX_PANE", "")
    if caller_name != lead_name or caller_pane_ref != expected_lead_pane_ref:
        suffix = (
            ", aber nicht das ursprüngliche Haupt-Pane: von außen 'bov lead' neu setzen)"
            if caller_name == lead_name
            else ")"
        )
        return reject(
            f"nur die Haupt-Session '{lead_name}' darf das (aufrufendes Pane: {caller_name or 'außerhalb bov'}{suffix}"
        )

    if target_name == lead_name:
        return reject("Ziel ist die Haupt-Session selbst")

    allowed_targets_raw = run_tmux("show-options", "-gqv", "@bov_targets")
    if allowed_targets_raw and target_name not in allowed_targets_raw.split(","):
        return reject(f"'{target_name}' steht nicht in [control] targets")

    return GateGrantDto(lead_name=lead_name, target_pane_ref=find_pane_ref(target_name))


def send(
    run_tmux: Callable[..., str],
    socket_name: str,
    target_name: str,
    text: str,
    find_pane_ref: Callable[[str], str],
    should_press_enter: bool = True,
) -> str | None:
    gate_result = authorize_control_action(run_tmux, socket_name, "send", target_name, find_pane_ref, text)
    if isinstance(gate_result, str):
        return gate_result

    rejection_reason = check_text(text)
    if rejection_reason is None and looks_like_prompt(run_tmux("capture-pane", "-p", "-t", gate_result.target_pane_ref)):
        rejection_reason = "Ziel wartet vermutlich auf eine Berechtigungsabfrage: bitte selbst bedienen"

    if rejection_reason is not None:
        log("send", gate_result.lead_name, target_name, text, f"abgelehnt: {rejection_reason}")
        return rejection_reason

    # Prefix marks the text as a peer-agent message rather than direct user input.
    run_tmux("send-keys", "-t", gate_result.target_pane_ref, "-l", f"[bov lead {gate_result.lead_name}] {text}")
    if should_press_enter:
        run_tmux("send-keys", "-t", gate_result.target_pane_ref, "Enter")
    log("send", gate_result.lead_name, target_name, text, "ok")
    return None


def read(
    run_tmux: Callable[..., str],
    socket_name: str,
    target_name: str,
    line_count: int,
    find_pane_ref: Callable[[str], str],
) -> tuple[str | None, str | None]:
    gate_result = authorize_control_action(run_tmux, socket_name, "read", target_name, find_pane_ref)
    if isinstance(gate_result, str):
        return None, gate_result

    clamped_lines = min(max(line_count, MIN_READ_LINES), MAX_READ_LINES)
    captured = run_tmux("capture-pane", "-p", "-t", gate_result.target_pane_ref, "-S", f"-{clamped_lines}")
    log("read", gate_result.lead_name, target_name, f"{line_count} Zeilen", "ok")
    return captured, None
