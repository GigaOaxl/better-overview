#!/usr/bin/env python3
"""bov: tmux workspace launcher for parallel AI CLI sessions."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import control
import grids
import modules
import subagents
import usage

# Dedicated tmux socket keeps bov isolated from the user's regular tmux server.
SOCKET_NAME = SESSION_NAME = os.environ.get("BOV_SOCK", "bov")
SCRIPT_PATH = Path(__file__).resolve()
NO_SERVER_ERROR = "bov: kein bov-Server aktiv (erst 'bov start')"

DEFAULT_TERMINAL_COLS = 200
DEFAULT_TERMINAL_ROWS = 50
MIN_TERMINAL_ROWS = 5
HISTORY_LIMIT = 50_000
STATUS_INTERVAL_SECONDS = 5
STATUS_RIGHT_LENGTH = 68
STATUS_LEFT_LENGTH = 26
STATUS_TEXT_MAX_CHARS = 60
FAST_CRASH_WINDOW_SECONDS = 3
RELAYOUT_DEBOUNCE_SECONDS = 0.3
GRAB_TITLE_TAIL_BYTES = 3_000_000
GRAB_NAME_MAX_CHARS = 40
GRAB_PREVIEW_MAX_CHARS = 30
GRAB_WAIT_POLL_SECONDS = 0.2
MENU_ERROR_DURATION_MS = 4000
DEFAULT_READ_LINES = 40
PLACEHOLDER_SLEEP_SECONDS = 2_147_483_647

MODULE_CMD_PATTERN = re.compile(r"modules\.py\s+(status|chat)\b")
AI_TITLE_PATTERN = re.compile(r'"aiTitle":"([^"]+)"')
CONFIRM_YES_ANSWERS = frozenset({"j", "ja", "y", "yes"})
VALID_MODULE_TYPES = frozenset(item.value for item in modules.ModuleTypeEnum)


class ThemeNameEnum(StrEnum):
    ASCII = "ascii"
    NORTON = "norton"


@dataclass(frozen=True)
class ThemeSpecDto:
    border_lines: str
    border_color: str
    active_color: str
    border_format: str
    status_left: str


# Kästchen rechts in der Rahmenzeile; leer = ganz weg.
SUBAGENT_BADGE = "#{{?@bov_sub,#[align=right]{start}#[fg=black]#[bg=colour109] #{{@bov_sub}} #[default]{end},}}"
# Ab dieser tmux-Version ist ein einzelner Bereich der Rahmenzeile anklickbar (range=control).
CLICKABLE_TOP_VERSION = (3, 7)

THEMES: dict[str, ThemeSpecDto] = {
    ThemeNameEnum.ASCII: ThemeSpecDto(
        border_lines="simple",
        border_color="default",
        active_color="default",
        border_format="#{?pane_active,#[reverse bold],#[bold]} +[ #{@bov_name} ]+ #[default]",
        status_left=" [ Menue anklicken ] ",
    ),
    ThemeNameEnum.NORTON: ThemeSpecDto(
        border_lines="double",
        border_color="cyan",
        active_color="yellow",
        border_format="#{?pane_active,#[reverse bold],#[bold]} #{@bov_name} #[default]",
        status_left=" ☰ Menü anklicken │ ",
    ),
}

MENU_LAYOUT_CHOICES: tuple[tuple[str, str], ...] = (
    ("Automatisch (alles gleich groß)", "tiled"),
    ("Eine groß, Rest rechts daneben", "main-left"),
    ("Eine groß rechts", "main-right"),
    ("Zwei nebeneinander", "half"),
    ("Drei nebeneinander", "thirds"),
    ("Vier (2x2)", "quad"),
    ("Sechs (2x3)", "sixer"),
    ("Neun (3x3)", "nine"),
    ("Nur eine, ganzes Fenster", "full"),
)

# Marks windows as manually resized unless the event came from zoom toggling or status auto-fitting.
RESIZE_HOOK = (
    'set-option -wF @bov_custom "#{?#{||:#{window_zoomed_flag},#{||:#{@bov_was_zoomed},#{@bov_auto}}},#{@bov_custom},1}" ; '
    'set-option -wF @bov_was_zoomed "#{window_zoomed_flag}"'
)


@dataclass(frozen=True)
class SessionSpecDto:
    name: str
    cmd: str | None = None
    cwd: str | None = None
    module_type: str | None = None


@dataclass(frozen=True)
class WorkspaceSpecDto:
    name: str
    layout: str
    sessions: tuple[SessionSpecDto, ...]


@dataclass(frozen=True)
class ControlSpecDto:
    lead: str | None = None
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfigDto:
    theme: str
    is_status_enabled: bool
    workspaces: tuple[WorkspaceSpecDto, ...]
    control: ControlSpecDto
    border: str = "auto"  # auto | top | bottom: Lage der Namenszeile, fest statt von der tmux-Version abhängig


@dataclass(frozen=True)
class WindowStateDto:
    width: int
    height: int
    pane_count: int
    is_zoomed: bool

    @classmethod
    def from_tmux_output(cls, raw_output: str) -> WindowStateDto:
        width, height, pane_count, zoomed = raw_output.split()
        return cls(
            width=int(width),
            height=int(height),
            pane_count=int(pane_count),
            is_zoomed=zoomed == "1",
        )


@dataclass(frozen=True)
class DiscoveredSessionDto:
    session_uuid: str
    title: str
    working_dir: str
    process_id: int
    status: str | None


def run_tmux(*args: str) -> str:
    result = subprocess.run(["tmux", "-L", SOCKET_NAME, *args], capture_output=True, text=True)
    if result.returncode:
        stderr = result.stderr.strip()
        if "no server running" in stderr or "error connecting" in stderr or not stderr:
            sys.exit(NO_SERVER_ERROR)
        if "no space for new pane" in stderr:
            sys.exit("bov: kein Platz für eine weitere Session (Terminal zu klein)")
        sys.exit(f"bov: tmux {args[0]} fehlgeschlagen: {stderr}")
    return result.stdout.strip()


def is_server_alive() -> bool:
    return subprocess.run(["tmux", "-L", SOCKET_NAME, "has-session", "-t", SESSION_NAME], capture_output=True).returncode == 0


def list_workspace_names() -> list[str]:
    return run_tmux("list-windows", "-F", "#{window_name}").splitlines()


def list_session_names() -> list[str]:
    return [name for name in run_tmux("list-panes", "-a", "-F", "#{@bov_name}").splitlines() if name]


def window_target(workspace_name: str, must_exist: bool = True) -> str:
    # '=' forces an exact tmux window match instead of prefix or index resolution.
    if must_exist and workspace_name not in list_workspace_names():
        sys.exit(f"bov: Verbund '{workspace_name}' nicht gefunden (vorhanden: {', '.join(list_workspace_names())})")
    return f"{SESSION_NAME}:={workspace_name}"


def validate_name(value: object, label: str = "Name") -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{label} darf nicht leer sein"
    if value.startswith("%"):
        return f"{label} '{value}' darf nicht mit % beginnen (sieht aus wie eine Pane-ID)"
    if label == "Verbund" and (":" in value or "." in value):
        return f"Verbund '{value}': Punkt und Doppelpunkt sind im Namen nicht erlaubt"
    return None


def load(path: str | Path) -> AppConfigDto:
    try:
        raw_cfg = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        sys.exit(f"bov: Config {path} nicht lesbar: {exc}")

    def fail(message: str) -> None:
        sys.exit(f"bov: Config {path}: {message}")

    theme_name = raw_cfg.get("theme", ThemeNameEnum.ASCII.value)
    if not isinstance(theme_name, str) or theme_name not in THEMES:
        fail(f"unbekanntes Theme '{theme_name}' (gibt es: {', '.join(THEMES)})")

    raw_workspaces = raw_cfg.get("verbund")
    if not raw_workspaces:
        fail("kein [[verbund]] vorhanden")
    if not isinstance(raw_workspaces, list) or not all(isinstance(item, dict) for item in raw_workspaces):
        fail("verbund muss als [[verbund]] geschrieben werden")

    seen_session_names: set[str] = set()
    seen_workspace_names: set[str] = set()
    workspaces: list[WorkspaceSpecDto] = []

    for raw_ws in raw_workspaces:
        ws_name = raw_ws.get("name")
        ws_error = validate_name(ws_name, "Verbund")
        if ws_error:
            fail(ws_error)
        if ws_name in seen_workspace_names:
            fail(f"Verbund '{ws_name}' doppelt")
        seen_workspace_names.add(ws_name)

        raw_sessions = raw_ws.get("session")
        if not isinstance(raw_sessions, list) or not raw_sessions or not all(isinstance(item, dict) for item in raw_sessions):
            fail(f"Verbund '{ws_name}' braucht mindestens eine [[verbund.session]]")

        sessions: list[SessionSpecDto] = []
        for raw_session in raw_sessions:
            session_name = raw_session.get("name")
            session_error = validate_name(session_name, "Session-Name")
            if session_error:
                fail(f"in Verbund '{ws_name}': {session_error}")
            if session_name in seen_session_names:
                fail(f"Session-Name '{session_name}' doppelt (Namen müssen eindeutig sein)")
            seen_session_names.add(session_name)

            for field_name in ("cmd", "cwd", "type"):
                if field_name in raw_session and not isinstance(raw_session[field_name], str):
                    fail(f"Session '{session_name}': {field_name} muss ein Text sein")

            module_type = raw_session.get("type")
            if module_type is not None and module_type not in VALID_MODULE_TYPES:
                fail(f"unbekannter Modul-Typ '{module_type}' (gibt es: chat, status)")

            sessions.append(
                SessionSpecDto(
                    name=session_name,
                    cmd=raw_session.get("cmd"),
                    cwd=raw_session.get("cwd"),
                    module_type=module_type,
                )
            )

        workspaces.append(
            WorkspaceSpecDto(
                name=ws_name,
                layout=str(raw_ws.get("layout", "tiled")),
                sessions=tuple(sessions),
            )
        )

    raw_control = raw_cfg.get("control", {})
    if raw_control:
        if (
            not isinstance(raw_control, dict)
            or raw_control.get("lead") not in seen_session_names
            or not isinstance(raw_control.get("targets", []), list)
            or not set(map(str, raw_control.get("targets", []))) <= seen_session_names
        ):
            fail("[control] lead und targets müssen Session-Namen aus der Config sein")
        control_spec = ControlSpecDto(
            lead=raw_control.get("lead"),
            targets=tuple(str(target) for target in raw_control.get("targets", [])),
        )
    else:
        control_spec = ControlSpecDto()

    border = raw_cfg.get("border", "auto")
    if border not in ("auto", "top", "bottom"):
        fail(f"border: '{border}' unbekannt (auto, top oder bottom)")

    return AppConfigDto(
        border=border,
        theme=theme_name,
        is_status_enabled=bool(raw_cfg.get("status", True)),
        workspaces=tuple(workspaces),
        control=control_spec,
    )


def supports_clickable_top(version: str) -> bool:
    found = re.search(r"(\d+)\.(\d+)", version)
    return bool(found) and (int(found[1]), int(found[2])) >= CLICKABLE_TOP_VERSION


def border_options(version: str, border_format: str, border: str = "auto") -> tuple[str, str]:
    """(Position, Format): neues tmux oben mit klickbarem Kästchen, älteres unten (oben meldet es keine Klicks)."""
    is_top = supports_clickable_top(version)
    badge = SUBAGENT_BADGE.format(start="#[range=control|9]" if is_top else "", end="#[norange]" if is_top else "")
    marked = "#{?pane_marked,#[bg=yellow#,fg=black] ⇄ #{@bov_name}: Ziel anklicken #[default],#{@bov_name}}"
    position = border if border in ("top", "bottom") else ("top" if is_top else "bottom")
    return position, border_format.replace("#{@bov_name}", marked) + badge


def server_version() -> str:
    return run_tmux("display-message", "-p", "#{version}")


def apply_theme(theme_name: str) -> None:
    theme = THEMES[theme_name]
    status_bg = theme.active_color if theme.active_color != "default" else "white"
    border_position, border_format = border_options(server_version(), theme.border_format, run_tmux("show-options", "-gqv", "@bov_border") or "auto")
    options = (
        ("pane-border-lines", theme.border_lines),
        ("pane-border-status", border_position),
        ("pane-border-format", border_format),
        ("pane-border-style", f"fg={theme.border_color}"),
        ("pane-active-border-style", f"fg={theme.active_color},bold"),
        ("status-style", f"fg=black,bg={status_bg}"),
        ("status-left", theme.status_left),
        ("status-left-length", str(STATUS_LEFT_LENGTH)),
        ("@bov_theme", theme_name),
    )
    for key, value in options:
        run_tmux("set-option", "-g", key, value)


def apply_global_style(config: AppConfigDto) -> None:
    run_tmux("set-option", "-g", "@bov_border", config.border)
    apply_theme(config.theme)
    base_options = (
        ("mouse", "on"),
        ("history-limit", str(HISTORY_LIMIT)),
        ("status-interval", str(STATUS_INTERVAL_SECONDS)),
        ("status-right-length", str(STATUS_RIGHT_LENGTH)),
    )
    for key, value in base_options:
        run_tmux("set-option", "-g", key, value)
    apply_status_right(config.is_status_enabled)


def apply_status_right(is_status_enabled: bool) -> None:
    # status-right ist zugleich der Taktgeber für die Unteragenten-Kästchen (läuft alle STATUS_INTERVAL_SECONDS).
    badges = f"#(BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} badges)"
    status = f"#(BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} status) " if is_status_enabled else ""
    run_tmux("set-option", "-g", "status-right", f"{badges}{status}%H:%M")


def refresh_running_server() -> None:
    """Beim Wiederankoppeln Aussehen, Tasten und Hooks nachziehen, ohne dass Sessions neu starten."""
    theme_name = run_tmux("show-options", "-gqv", "@bov_theme")
    if theme_name in THEMES:
        apply_theme(theme_name)
    apply_status_right(" status)" in run_tmux("show-options", "-gqv", "status-right"))
    register_keybindings()
    register_hooks()


def format_status_bar() -> str:
    rows = modules.load_labelled_sessions()
    busy_labels = [row.label for row in rows if row.status == modules.SessionStatusEnum.BUSY]
    idle_labels = [row.label for row in rows if row.status != modules.SessionStatusEnum.BUSY]

    summary = f"{len(busy_labels)} arbeiten, {len(idle_labels)} warten" if rows else "keine Sessions"
    limit_text = usage.format_claude_limits(usage.collect_claude(usage.detect_uses(), usage.read_always()))
    if limit_text:
        summary = f"{limit_text} | {summary}"

    ordered_labels = busy_labels + idle_labels
    if ordered_labels:
        extra_suffix = f" +{len(ordered_labels) - 1}" if len(ordered_labels) > 1 else ""
        summary += f": {ordered_labels[0]}{extra_suffix}"

    return summary if len(summary) <= STATUS_TEXT_MAX_CHARS else summary[: STATUS_TEXT_MAX_CHARS - 1] + "…"


def fit_status_panes_in_window(window_ref: str) -> None:
    pane_rows = run_tmux("list-panes", "-t", window_ref, "-F", "#{pane_id}\t#{@bov_type}\t#{pane_width}").splitlines()
    status_panes = [
        parts
        for row in pane_rows
        if len(parts := row.split("\t")) == 3 and parts[1] == modules.ModuleTypeEnum.STATUS
    ]
    if not status_panes:
        return

    for pane_ref, _, pane_width in status_panes:
        rendered = modules.render_status_view(use_color=False, width=int(pane_width))
        run_tmux("set-option", "-p", "-t", pane_ref, "@bov_grid_w", pane_width)
        modules.fit_status_pane(
            pane_ref,
            rendered.line_count,
            rendered.max_visible_width,
            socket_name=SOCKET_NAME,
            is_forced=True,
        )


def read_window_option(raw_options: str, key: str, default: str = "") -> str:
    prefix = f"{key} "
    for line in raw_options.splitlines():
        if line.startswith(prefix):
            return line.split(None, 1)[1]
    return default


def apply_layout(window_ref: str, layout_name: str | None = None, is_changed_only: bool = False) -> None:
    raw_options = run_tmux("show-options", "-w", "-t", window_ref)
    resolved_layout = layout_name or read_window_option(raw_options, "@bov_layout", "tiled")
    if not grids.is_known_layout(resolved_layout):
        available = ", ".join(sorted(grids.GRIDS | dict.fromkeys(grids.PRESETS)))
        sys.exit(f"bov: unbekanntes Grid '{resolved_layout}' (gibt es: {available})")

    state = WindowStateDto.from_tmux_output(
        run_tmux("display-message", "-p", "-t", window_ref, "#{window_width} #{window_height} #{window_panes} #{window_zoomed_flag}")
    )
    if is_changed_only and state.is_zoomed:
        return

    signature = f"{state.pane_count}x{state.width}x{state.height}"
    previous_signature = read_window_option(raw_options, "@bov_sig")
    if is_changed_only and previous_signature == signature:
        return

    is_custom_layout = read_window_option(raw_options, "@bov_custom") == "1"
    if is_changed_only and is_custom_layout and previous_signature.startswith(f"{state.pane_count}x"):
        run_tmux("set-option", "-w", "-t", window_ref, "@bov_sig", signature)
        return

    run_tmux("set-option", "-w", "-t", window_ref, "@bov_layout", resolved_layout)
    run_tmux("set-option", "-w", "-t", window_ref, "@bov_sig", signature)
    run_tmux("set-option", "-w", "-t", window_ref, "@bov_custom", "0")
    run_tmux("set-option", "-w", "-t", window_ref, "@bov_was_zoomed", "0")

    tmux_layout = (
        resolved_layout
        if resolved_layout in grids.PRESETS
        else grids.layout(resolved_layout, state.pane_count, state.width, state.height)
    )
    if subprocess.run(["tmux", "-L", SOCKET_NAME, "select-layout", "-t", window_ref, tmux_layout], capture_output=True).returncode:
        run_tmux("select-layout", "-t", window_ref, "tiled")
    fit_status_panes_in_window(window_ref)


def relayout_all_windows(is_changed_only: bool = False) -> None:
    for window_ref in run_tmux("list-windows", "-F", "#{window_id}").splitlines():
        apply_layout(window_ref, is_changed_only=is_changed_only)


def find_pane_ref(name_or_ref: str) -> str:
    for line in run_tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}").splitlines():
        pane_ref, _, pane_name = line.partition(" ")
        if pane_name == name_or_ref or pane_ref == name_or_ref:
            return pane_ref
    sys.exit(f"bov: Session '{name_or_ref}' nicht gefunden")


def wrap_crash_guard(command: str, session_name: str) -> str:
    # Keep fast-failing commands visible so users see why startup failed instead of a silently vanishing pane.
    error_message = f"bov: '{session_name}' konnte nicht starten (Befehl: {command}, Code '$r'). Enter zum Schließen."
    safe_message = error_message.replace('"', "'")
    shell_script = (
        f"t=$(date +%s); ( {command}\n); r=$?; "
        f'if [ $r -ne 0 ] && [ $(( $(date +%s) - t )) -lt {FAST_CRASH_WINDOW_SECONDS} ]; '
        f'then printf \'%s\\n\' "{safe_message}"; read x; fi'
    )
    return "sh -c " + shlex.quote(shell_script)


def create_pane(target_window: str, spec: SessionSpecDto, is_first_pane: bool) -> str:
    # Store names in @bov_name because AI CLIs frequently overwrite tmux's built-in pane_title.
    if spec.module_type is not None:
        command = f"python3 {SCRIPT_PATH.parent / 'modules.py'} {spec.module_type}"
    else:
        command = wrap_crash_guard(spec.cmd or "bash", spec.name)

    cwd_args = ["-c", spec.cwd] if spec.cwd else []
    if is_first_pane:
        workspace_name = target_window.split(":=", 1)[1]
        pane_ref = run_tmux("new-window", "-d", "-t", f"{SESSION_NAME}:", "-n", workspace_name, "-P", "-F", "#{pane_id}", *cwd_args, command)
    else:
        last_pane_ref = run_tmux("list-panes", "-t", target_window, "-F", "#{pane_id}").splitlines()[-1]
        pane_ref = run_tmux("split-window", "-d", "-t", last_pane_ref, "-P", "-F", "#{pane_id}", *cwd_args, command)

    run_tmux("set-option", "-p", "-t", pane_ref, "@bov_name", spec.name)
    detected_type = spec.module_type
    if detected_type is None and spec.cmd:
        cmd_match = MODULE_CMD_PATTERN.search(spec.cmd)
        if cmd_match is not None:
            detected_type = cmd_match.group(1)
    if detected_type is not None:
        run_tmux("set-option", "-p", "-t", pane_ref, "@bov_type", detected_type)
    return pane_ref


def configure_lead(lead_name: str | None, targets: tuple[str, ...] | list[str]) -> None:
    lead_pane_ref = find_pane_ref(lead_name) if lead_name else ""
    run_tmux("set-option", "-g", "@bov_lead", lead_name or "")
    run_tmux("set-option", "-g", "@bov_lead_pane", lead_pane_ref)
    run_tmux("set-option", "-g", "@bov_targets", ",".join(targets))


def register_keybindings() -> None:
    open_menu_cmd = f"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} menu '#{{client_name}}'"
    run_tmux("bind-key", "-n", "F1", "run-shell", open_menu_cmd)
    run_tmux("bind-key", "m", "run-shell", open_menu_cmd)
    run_tmux("bind-key", "-n", "MouseDown1StatusLeft", "run-shell", open_menu_cmd)
    open_agents_cmd = f"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} agents"
    run_tmux("bind-key", "u", "run-shell", "-b", f"{open_agents_cmd} '#{{pane_id}}' '#{{client_name}}'")
    click_cmd = f"{open_agents_cmd} '#{{pane_id}}' '#{{client_name}}'"
    if supports_clickable_top(server_version()):
        run_tmux("bind-key", "-n", "MouseDown1Control9", "run-shell", "-b", "-t", "=", click_cmd)
        sub_cmd = "display-message -p ''"
    else:
        sub_cmd = f'run-shell -b -t = "{click_cmd}"'
    # Up statt Down: Ziehen an der Linie (Größe ändern) endet mit DragEnd und öffnet nichts.
    # Klick auf Titelzeile: Feld markieren, zweiter Klick auf anderes Feld tauscht (ersten Klick nochmal = abbrechen).
    swap_cmd = f"run-shell -b -t = \"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} clickswap '#{{pane_id}}' '#{{client_name}}'\""
    run_tmux("bind-key", "-n", "S-F2", "select-pane", "-M", ";", "display-message", "-d", "2000", "Tauschen abgebrochen")
    run_tmux("bind-key", "-n", "F2", "run-shell", "-b", f"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} clickswap '#{{pane_id}}' '#{{client_name}}'")
    run_tmux("bind-key", "-n", "MouseUp1Border", "if-shell", "-F", "-t", "=", "#{@bov_sub}", sub_cmd, swap_cmd)


def register_hooks() -> None:
    relayout_cmd = f"run-shell -b 'sleep {RELAYOUT_DEBOUNCE_SECONDS}; BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} relayout --changed'"
    for hook_name in ("client-resized", "pane-exited"):
        run_tmux("set-hook", "-g", hook_name, relayout_cmd)
    run_tmux("set-hook", "-g", "after-resize-pane", RESIZE_HOOK)


def build_workspace_server(config: AppConfigDto, is_detached: bool = False) -> None:
    if is_server_alive():
        sys.exit("bov: läuft bereits (bov stop zum Beenden, oder BOV_SOCK anders setzen)")

    cols, rows = (
        (DEFAULT_TERMINAL_COLS, DEFAULT_TERMINAL_ROWS)
        if is_detached or not sys.stdout.isatty()
        else tuple(shutil.get_terminal_size())
    )
    run_tmux(
        "new-session", "-d", "-s", SESSION_NAME,
        "-x", str(cols), "-y", str(max(rows - 1, MIN_TERMINAL_ROWS)),
        f"sleep {PLACEHOLDER_SLEEP_SECONDS}",
    )
    try:
        apply_global_style(config)
        for workspace in config.workspaces:
            target = window_target(workspace.name, must_exist=False)
            for index, session in enumerate(workspace.sessions):
                create_pane(target, session, is_first_pane=(index == 0))
                # Apply grid after every split so tmux does not run out of split space on large layouts.
                apply_layout(target, workspace.layout)
        run_tmux("kill-window", "-t", f"{SESSION_NAME}:0")
        run_tmux("select-window", "-t", window_target(config.workspaces[0].name))
        configure_lead(config.control.lead, config.control.targets)
        register_keybindings()
        register_hooks()
    except SystemExit:
        subprocess.run(["tmux", "-L", SOCKET_NAME, "kill-server"], capture_output=True)
        raise


def discover_claude_sessions() -> list[DiscoveredSessionDto]:
    discovered: list[DiscoveredSessionDto] = []
    for session_file in sorted(Path.home().glob(".claude/sessions/*.json")):
        try:
            raw = json.loads(session_file.read_text())
            process_id = int(raw["pid"])
            if not Path(f"/proc/{process_id}").exists():
                continue
            session_uuid = str(raw["sessionId"])
            title = str(raw.get("name") or "?")
            for transcript_path in Path.home().glob(f".claude/projects/*/{session_uuid}.jsonl"):
                with transcript_path.open("rb") as handle:
                    handle.seek(max(0, transcript_path.stat().st_size - GRAB_TITLE_TAIL_BYTES))
                    matches = AI_TITLE_PATTERN.findall(handle.read().decode(errors="replace"))
                if matches:
                    title = matches[-1]
            discovered.append(
                DiscoveredSessionDto(
                    session_uuid=session_uuid,
                    title=title,
                    working_dir=str(raw.get("cwd", Path.home())),
                    process_id=process_id,
                    status=raw.get("status"),
                )
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return discovered


def can_adopt_live_process() -> bool:
    try:
        ptrace_scope = int(Path("/proc/sys/kernel/yama/ptrace_scope").read_text())
    except (OSError, ValueError):
        ptrace_scope = 0

    for tool_name in ("reptyr", "gdb"):
        tool_path = shutil.which(tool_name)
        if not tool_path:
            return False
        capabilities = (
            subprocess.run(["getcap", os.path.realpath(tool_path)], capture_output=True, text=True).stdout
            if shutil.which("getcap")
            else ""
        )
        if "cap_sys_ptrace" not in capabilities and ptrace_scope != 0:
            return False
    return True


def pause_if_in_popup() -> None:
    if is_inside_bov():
        input("\nEnter zum Schließen. ")


def grab_running_sessions(args: list[str]) -> None:
    is_copy_mode = "--kopie" in args
    selections = [arg for arg in args if arg != "--kopie"]
    print("Suche laufende Claude-Sessions …")

    found = discover_claude_sessions()
    if not found:
        sys.exit("bov: keine laufenden Claude-Sessions gefunden")

    if not selections:
        for index, session in enumerate(found, 1):
            folder_label = Path(session.working_dir).name or session.working_dir
            print(f"{index}  {session.title}  [{session.status or 'unbekannt'}]  {folder_label}")
        print("\nWelche sollen in bov? Nummern mit Leerzeichen (z.B. 1 3), 'alle', oder Enter zum Abbrechen.")
        selections = input("> ").replace(",", " ").split()

    if not selections:
        print("bov: nichts gewählt, nichts verändert.")
        return pause_if_in_popup()

    if [token.lower() for token in selections] in (["all"], ["alle"]):
        chosen = found
    else:
        invalid = [token for token in selections if not (token.isdigit() and 0 < int(token) <= len(found))]
        if invalid:
            print(f"bov: '{' '.join(invalid)}' ist keine gültige Nummer (es gibt 1 bis {len(found)}). Nichts verändert.")
            return pause_if_in_popup()
        unique_indices = dict.fromkeys(int(token) for token in selections)
        chosen = [found[idx - 1] for idx in unique_indices]

    caller_ancestors = control.ancestor_process_ids()
    own_sessions = [item for item in chosen if item.process_id in caller_ancestors]
    chosen = [item for item in chosen if item.process_id not in caller_ancestors]
    if own_sessions:
        print(f"bov: übersprungen (hier läuft bov gerade drin): {', '.join(item.title for item in own_sessions)}")

    can_adopt = not is_copy_mode and can_adopt_live_process()
    adoptable_pids = {item.process_id for item in chosen} if can_adopt else set()

    busy_unadoptable = [
        item for item in chosen if item.status == modules.SessionStatusEnum.BUSY and item.process_id not in adoptable_pids
    ]
    chosen = [item for item in chosen if item not in busy_unadoptable]
    if busy_unadoptable:
        labels = ", ".join(item.title[:GRAB_PREVIEW_MAX_CHARS] for item in busy_unadoptable)
        print(f"bov: übersprungen, arbeitet gerade (später nochmal versuchen): {labels}")

    to_adopt = [item for item in chosen if item.process_id in adoptable_pids]
    to_restart = [item for item in chosen if item.process_id not in adoptable_pids and not is_copy_mode]

    prompts = (
        (to_adopt, "Diese Sessions jetzt hierher umziehen (laufen ohne Unterbrechung weiter, nichts wird beendet)"),
        (
            to_restart,
            "Die alte(n) Terminal-Session(s) jetzt beenden und hier fortsetzen "
            "(Umzug ohne Beenden geht hier nicht: reptyr/gdb fehlen oder haben keine Berechtigung)",
        ),
    )
    for group, question in prompts:
        if not group:
            continue
        labels = ", ".join(item.title[:GRAB_PREVIEW_MAX_CHARS] for item in group)
        if input(f"{question}: {labels}? (j/n) ").strip().lower() not in CONFIRM_YES_ANSWERS:
            print("bov: nichts verändert. Deine Sessions laufen unberührt weiter.")
            chosen = [item for item in chosen if item not in group]
        elif group is to_restart:
            for item in group:
                os.kill(item.process_id, signal.SIGTERM)

    if not chosen:
        print("bov: nichts übernommen.")
        return pause_if_in_popup()

    is_fresh_server = not is_server_alive()
    if is_fresh_server:
        starter_config = AppConfigDto(
            theme=ThemeNameEnum.NORTON.value,
            is_status_enabled=True,
            workspaces=(
                WorkspaceSpecDto(
                    name="Sessions",
                    layout="tiled",
                    sessions=(SessionSpecDto(name="shell", cmd="bash"),),
                ),
            ),
            control=ControlSpecDto(),
        )
        build_workspace_server(starter_config, is_detached=False)

    existing_names = list_session_names()
    for item in chosen:
        pane_name = item.title[:GRAB_NAME_MAX_CHARS]
        while pane_name in existing_names:
            pane_name += "'"

        if item.process_id in adoptable_pids:
            command = f"python3 {SCRIPT_PATH.parent / 'adopt.py'} {item.process_id}"
        else:
            resume_cmd = f"claude --resume {item.session_uuid}" + (" --fork-session" if is_copy_mode else "")
            if is_copy_mode:
                command = resume_cmd
            else:
                command = f"sh -c 'while kill -0 {item.process_id} 2>/dev/null; do sleep {GRAB_WAIT_POLL_SECONDS}; done; exec {resume_cmd}'"

        is_new_window = "Sessions" not in list_workspace_names()
        create_pane(
            window_target("Sessions", must_exist=False),
            SessionSpecDto(name=pane_name, cmd=command, cwd=item.working_dir),
            is_first_pane=is_new_window,
        )
        apply_layout(window_target("Sessions"))
        existing_names.append(pane_name)

    if is_fresh_server:
        run_tmux("kill-pane", "-t", find_pane_ref("shell"))
        relayout_all_windows(is_changed_only=True)
    attach_to_server()


def show_menu(client_name: str, page: str = "") -> None:
    def run_action(*action_args: str) -> str:
        return f'run-shell -b "BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} act {" ".join(action_args)}"'

    def prompt_action(prompt_text: str, *action_args: str) -> str:
        return f'command-prompt -p "{prompt_text}" "run-shell -b \\"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} act {" ".join(action_args)}\\""'

    items: list[str] = []
    if page == "drop":
        title = "Welche Session entfernen?"
        for index, line in enumerate(run_tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}").splitlines()):
            pane_ref, _, pane_name = line.partition(" ")
            if pane_name:
                shortcut = str(index + 1) if index < 9 else ""
                items.extend([pane_name, shortcut, run_action("drop", pane_ref)])
    elif page == "layout":
        title = "Anordnung wählen"
        for index, (label, grid_name) in enumerate(MENU_LAYOUT_CHOICES, 1):
            items.extend([label, str(index), run_action("layout", grid_name)])
    elif page == "info":
        title = "Info-Felder (nur lesend)"
        chat_cmd = f"'python3 {SCRIPT_PATH.parent / 'modules.py'} chat'"
        status_cmd = f"'python3 {SCRIPT_PATH.parent / 'modules.py'} status'"
        log_cmd = f"'tail -n 30 -F {Path.home() / '.bov' / 'control.log'}'"
        items = [
            "Agenten-Chat (Verlauf zwischen Sessions)", "v", run_action("add", "Agenten-Chat", chat_cmd),
            "Status-Liste (busy/idle)", "t", run_action("add", "Status", status_cmd),
            "Steuer-Protokoll (was die Haupt-Session tat)", "p", run_action("add", "Steuer-Protokoll", log_cmd),
            "", "", "",
            "Wer ist Haupt-Session?", "h",
            f'display-message -d {MENU_ERROR_DURATION_MS} "Haupt-Session: #{{?@bov_lead,#{{@bov_lead}},keine (setzen: im Terminal außerhalb von bov: bov lead <name>)}}"',
        ]
    elif page == "always":
        title = "Verbrauch immer anzeigen"
        chosen = usage.read_always()
        for index, (provider, (label, _)) in enumerate(usage.PROVIDERS.items(), 1):
            items.extend([f"{'[x]' if provider in chosen else '[ ]'} {label}", str(index), run_action("always", provider)])
    elif page == "theme":
        title = "Aussehen wählen"
        for index, theme_name in enumerate(THEMES, 1):
            items.extend([theme_name, str(index), run_action("theme", theme_name)])
    else:
        title = "bov: was möchtest du?"
        submenu = lambda subpage: f'run-shell "BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} menu {client_name} {subpage}"'
        items = [
            "-#[bold]Sessions", "", "",
            "Neue Claude-Session", "c", prompt_action("Name der neuen Session:", "add", "'%1'", "claude"),
            "Neue Shell (Terminal)", "s", prompt_action("Name:", "add", "'%1'", "bash"),
            "Meine offenen Claude-Sessions holen…", "h", f'display-popup -E -w 90% -h 70% "BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} grab"',
            "", "", "",
            "-#[bold]Ansicht", "", "",
            "Anordnung ändern…", "a", submenu("layout"),
            "Aussehen (Theme) wechseln…", "g", submenu("theme"),
            "Info-Felder öffnen… (Chat, Status, Protokoll)", "i", submenu("info"),
            "Verbrauch immer anzeigen…", "v", submenu("always"),
            "Unteragenten der aktiven Session…", "u", run_action("agents", "'#{pane_id}'", f"'{client_name}'"),
            "", "", "",
            "-#[bold]Aufräumen", "", "",
            "Diese Session schließen (die gerade aktive)", "x", run_action("drop", "'#{pane_id}'"),
            "Session entfernen…", "e", submenu("drop"),
            "", "", "",
            "Abkoppeln (alles läuft weiter)", "d", "detach-client",
            "Alles beenden", "q",
            f'confirm-before -p "Alles beenden? Laufende Sessions werden geschlossen (j/n)" -y "run-shell \'BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH} stop\'"',
        ]

    if not items:
        items = ["(nichts da)", "", ""]
    run_tmux("display-menu", "-c", client_name, "-T", f"#[align=centre] {title} ", "--", *items)


def is_inside_bov() -> bool:
    return os.path.basename(os.environ.get("TMUX", "").split(",")[0]) == SOCKET_NAME


def attach_to_server() -> None:
    if is_inside_bov():
        run_tmux("select-window", "-t", window_target("Sessions", must_exist=False))
        input("\nFertig. Enter zum Schließen. ")
        return

    # Clear TMUX so attaching also works when invoked from another tmux session.
    attach_env = {key: value for key, value in os.environ.items() if key != "TMUX"}
    subprocess.run(["tmux", "-L", SOCKET_NAME, "attach", "-t", SESSION_NAME], env=attach_env)
    if not is_server_alive():
        print("\nbov: alle Sessions sind geschlossen, bov ist beendet. Mit 'bov' startest du neu.")
    else:
        print("\nbov: abgekoppelt, alles läuft weiter. Mit 'bov' kommst du zurück, mit 'bov stop' beendest du alles.")


def run_welcome_prompt() -> None:
    print("\n  Willkommen bei bov: mehrere KI-Sessions in einem Fenster.\n")
    caller_ancestors = control.ancestor_process_ids()
    available_claude = [item for item in discover_claude_sessions() if item.process_id not in caller_ancestors]

    print("  Was möchtest du tun?\n")
    if available_claude:
        print(f"    1  Meine {len(available_claude)} offenen Claude-Sessions hierher holen")
    print("    2  Eine neue Claude-Session starten")
    print("    3  Nur ein normales Terminal starten")
    print("    4  Mit meiner Config-Datei starten (für Fortgeschrittene)")
    print("    0  Abbrechen\n")

    choice = input("  Nummer eingeben und Enter drücken: ").strip()
    if choice in ("", "0"):
        print("  Abgebrochen, nichts verändert.")
    elif choice == "1" and available_claude:
        grab_running_sessions([])
    elif choice in ("2", "3"):
        session_name = input("  Wie soll die Session heißen? (Enter = 'Arbeit') ").strip().lstrip("%") or "Arbeit"
        quick_config = AppConfigDto(
            theme=ThemeNameEnum.NORTON.value,
            is_status_enabled=True,
            workspaces=(
                WorkspaceSpecDto(
                    name="Sessions",
                    layout="tiled",
                    sessions=(SessionSpecDto(name=session_name, cmd="claude" if choice == "2" else "bash"),),
                ),
            ),
            control=ControlSpecDto(),
        )
        build_workspace_server(quick_config, is_detached=False)
        print("\n  Los geht's. Unten links steht 'Menü anklicken': dort fügst du weitere Sessions hinzu, ordnest an oder beendest.\n")
        attach_to_server()
    elif choice == "4":
        raw_path = input("  Pfad der Config (Enter = bov.toml): ").strip() or "bov.toml"
        config_path = Path(raw_path).expanduser()
        if not config_path.is_file():
            sys.exit(f"bov: Datei '{raw_path}' gibt es nicht. Nichts gestartet.")
        build_workspace_server(load(config_path), is_detached=False)
        attach_to_server()
    else:
        print(f"  '{choice}' kenne ich nicht. Nichts gestartet, starte 'bov' neu und tippe eine der angezeigten Nummern.")


USAGE = """bov: mehrere KI-Sessions in einem Fenster

  bov                         starten (ohne Config: geführt)
  bov grab [nr.. | alle]      laufende Claude-Sessions hierher holen
  bov add [<verbund>] <name> <befehl>   neue Session
  bov drop <name>             Session entfernen
  bov layout [<verbund>] <grid>         Anordnung ändern
  bov move <name> <verbund>   Session in anderen Verbund
  bov swap <a> <b>            zwei Sessions tauschen
  bov theme [name]            Aussehen (ascii, norton)
  bov lead [<name> [ziele..] | --off]   Haupt-Session (nur von außerhalb)
  bov send <name> <text>      (nur Haupt-Session) Text eintippen
  bov read <name> [zeilen]    (nur Haupt-Session) Inhalt lesen
  bov always [anbieter]       Verbrauch auch ohne Nutzung anzeigen
  bov status | bov stop       (Unteragenten ansehen: Prefix u)"""


def exit_with_usage(reason: str | None = None) -> None:
    sys.exit((f"bov: {reason}\n\n" if reason else "") + USAGE)


def active_workspace_name() -> str:
    return run_tmux("display-message", "-p", "-t", f"{SESSION_NAME}:", "#{window_name}")


def swap_panes(first_name: str, second_name: str) -> None:
    first_pane = find_pane_ref(first_name)
    second_pane = find_pane_ref(second_name)
    affected_windows = list(
        dict.fromkeys(run_tmux("display-message", "-p", "-t", ref, "#{window_id}") for ref in (first_pane, second_pane))
    )
    run_tmux("swap-pane", "-d", "-s", first_pane, "-t", second_pane)
    for window_ref in affected_windows:
        apply_layout(window_ref)


def main() -> None:
    is_detached = "--detach" in sys.argv
    argv = [arg for arg in sys.argv[1:] if arg != "--detach"]
    command = argv[0] if argv else "start"

    if command in ("help", "-h", "--help"):
        print(USAGE)
        return

    if command == "start":
        if not argv[1:] and is_server_alive() and not is_detached:
            refresh_running_server()
            attach_to_server()
            return
        config_candidates = (Path("bov.toml"), Path.home() / ".bov" / "bov.toml")
        if not argv[1:] and not is_detached and sys.stdin.isatty() and not any(path.exists() for path in config_candidates):
            run_welcome_prompt()
            return
        default_config = next((path for path in config_candidates if path.exists()), Path("bov.toml"))
        selected_config = argv[1] if len(argv) > 1 else default_config
        build_workspace_server(load(selected_config), is_detached=is_detached)
        if not is_detached:
            attach_to_server()
    elif command == "add" and len(argv) == 3:
        result = subprocess.run([sys.executable, str(SCRIPT_PATH), "add", active_workspace_name(), *argv[1:]])
        if result.returncode:
            sys.exit(result.returncode)
    elif command == "add" and len(argv) == 4:
        _, workspace_name, session_name, cmd = argv
        name_error = validate_name(session_name, "Session-Name") or validate_name(workspace_name, "Verbund")
        if name_error:
            sys.exit(f"bov: {name_error}")
        with control.state_lock():
            if session_name in list_session_names():
                sys.exit(f"bov: Session '{session_name}' gibt es schon (Namen müssen eindeutig sein)")
            is_new_window = workspace_name not in list_workspace_names()
            create_pane(
                window_target(workspace_name, must_exist=False),
                SessionSpecDto(name=session_name, cmd=cmd),
                is_first_pane=is_new_window,
            )
            apply_layout(window_target(workspace_name))
    elif command == "menu" and len(argv) in (2, 3):
        show_menu(argv[1], argv[2] if len(argv) == 3 else "")
    elif command == "act" and len(argv) > 1:
        # Wrapper for tmux display-menu actions so errors appear in the tmux status line instead of failing silently.
        sys.argv = ["bov", *argv[1:]]
        try:
            main()
        except SystemExit as exc:
            if exc.code not in (0, None):
                run_tmux("display-message", "-d", str(MENU_ERROR_DURATION_MS), str(exc.code))
    elif command == "layout" and len(argv) == 2:
        if not grids.is_known_layout(argv[1]) and argv[1] in list_workspace_names():
            sys.exit(f"bov: '{argv[1]}' ist ein Verbund. Aufruf: bov layout {argv[1]} <grid>  (z.B. quad, half, tiled)")
        apply_layout(window_target(active_workspace_name()), argv[1])
    elif command == "layout" and len(argv) == 3:
        apply_layout(window_target(argv[1]), argv[2])
    elif command == "relayout":
        relayout_all_windows(is_changed_only="--changed" in argv)
    elif command == "grab":
        grab_running_sessions(argv[1:])
    elif command == "drop" and len(argv) == 2:
        target = argv[1]
        if target not in list_session_names() and not target.startswith("%"):
            print(f"bov: Session '{target}' nicht vorhanden, nichts zu tun", file=sys.stderr)
        else:
            run_tmux("kill-pane", "-t", find_pane_ref(target))
            if is_server_alive():
                relayout_all_windows(is_changed_only=True)
            else:
                print("bov: letzte Session entfernt, bov-Server beendet")
    elif command == "clickswap" and len(argv) == 3:
        marked = [l.split()[0] for l in run_tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_marked}").splitlines() if l.endswith(" 1")]
        if not marked:
            run_tmux("select-pane", "-m", "-t", argv[1])
            run_tmux("display-message", "-c", argv[2], "-d", "4000", "Feld markiert: Titelzeile eines anderen Feldes anklicken zum Tauschen (nochmal dasselbe = abbrechen)")
        elif marked[0] == argv[1]:
            run_tmux("select-pane", "-M")
            run_tmux("display-message", "-c", argv[2], "-d", "2000", "Tauschen abgebrochen")
        elif run_tmux("display-message", "-p", "-t", marked[0], "#{window_id}") != run_tmux("display-message", "-p", "-t", argv[1], "#{window_id}"):
            run_tmux("display-message", "-c", argv[2], "-d", "4000", "Tauschen nur innerhalb eines Verbunds (Markierung bleibt, Umschalt+F2 bricht ab)")
        else:
            run_tmux("select-pane", "-M")
            swap_panes(marked[0], argv[1])
    elif command == "swap" and len(argv) == 3:
        swap_panes(argv[1], argv[2])
    elif command == "move" and len(argv) == 3:
        pane_ref = find_pane_ref(argv[1])
        destination_workspace = argv[2]
        if run_tmux("display-message", "-p", "-t", pane_ref, "#{window_name}") == destination_workspace:
            sys.exit(f"bov: '{argv[1]}' ist schon im Verbund '{destination_workspace}'")
        name_error = validate_name(destination_workspace, "Verbund")
        if name_error:
            sys.exit(f"bov: {name_error}")
        if destination_workspace not in list_workspace_names():
            run_tmux("break-pane", "-d", "-s", pane_ref, "-n", destination_workspace)
        else:
            run_tmux("join-pane", "-d", "-s", pane_ref, "-t", window_target(destination_workspace))
        relayout_all_windows(is_changed_only=True)
    elif command == "lead":
        if len(argv) > 1 and (is_inside_bov() or control.is_inside_server_process_tree(run_tmux)):
            sys.exit("bov: lead darf nur außerhalb von bov gesetzt werden (sonst könnte sich eine Session selbst Rechte geben)")
        if len(argv) == 1:
            print(run_tmux("show-options", "-gqv", "@bov_lead") or "keine Haupt-Session")
        elif argv[1] == "--off":
            configure_lead(None, ())
        else:
            existing = list_session_names()
            unknown_targets = [target for target in argv[2:] if target not in existing]
            if unknown_targets:
                sys.exit(f"bov: Ziel(e) nicht gefunden: {', '.join(unknown_targets)}")
            configure_lead(argv[1], argv[2:])
    elif command == "theme" and len(argv) <= 2:
        if len(argv) == 1:
            print(f"{run_tmux('show-options', '-gqv', '@bov_theme')} (gibt es: {', '.join(THEMES)})")
        elif argv[1] in THEMES:
            apply_theme(argv[1])
        else:
            sys.exit(f"bov: unbekanntes Theme '{argv[1]}' (gibt es: {', '.join(THEMES)})")
    elif command == "send" and len(argv) >= 3:
        text_parts = [arg for arg in argv[2:] if arg != "--no-enter"]
        error = control.send(
            run_tmux,
            SOCKET_NAME,
            argv[1],
            " ".join(text_parts),
            find_pane_ref,
            should_press_enter="--no-enter" not in argv,
        )
        if error is not None:
            sys.exit(f"bov: abgelehnt: {error}")
    elif command == "read" and len(argv) in (2, 3):
        if len(argv) == 3 and not argv[2].isdigit():
            exit_with_usage("read: Zeilenzahl muss eine Zahl sein")
        line_count = int(argv[2]) if len(argv) == 3 else DEFAULT_READ_LINES
        output, error = control.read(run_tmux, SOCKET_NAME, argv[1], line_count, find_pane_ref)
        if error is not None:
            sys.exit(f"bov: abgelehnt: {error}")
        print(output)
    elif command == "status":
        print(format_status_bar())
    elif command == "agents" and len(argv) == 3:
        pane = argv[1]
        viewer = f"BOV_SOCK={SOCKET_NAME} python3 {SCRIPT_PATH.parent / 'subagents.py'} view {shlex.quote(pane)}"
        run_tmux("display-popup", "-E", "-w", "80%", "-h", "70%", "-T", " Unteragenten ", "-c", argv[2], "-t", pane, viewer)
    elif command == "badges":
        subagents.update_badges()
        usage.detect_uses()  # im Takt nachsehen, damit auch kurze Helfer-Aufrufe gemerkt werden
    elif command == "always" and len(argv) <= 2:
        if len(argv) == 1:
            print(", ".join(usage.read_always()) or "nichts fest eingeblendet")
        elif argv[1] in usage.PROVIDERS:
            print(f"bov: {argv[1]} wird {'immer' if usage.toggle_always(argv[1]) else 'nur bei Nutzung'} angezeigt")
        else:
            sys.exit(f"bov: unbekannter Anbieter '{argv[1]}' (gibt es: {', '.join(usage.PROVIDERS)})")
    elif command == "stop":
        run_tmux("kill-server")
    else:
        exit_with_usage(None if command == "start" else f"'{' '.join(argv)}' passt zu keinem Befehl (oder Angaben fehlen)")


def cli() -> None:
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nbov: abgebrochen, nichts weiter verändert.")


if __name__ == "__main__":
    cli()
