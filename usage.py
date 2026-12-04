#!/usr/bin/env python3
"""Verbrauch je Anbieter: nur was ein bov-Pane gerade nutzt, plus 'immer anzeigen'."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import modules

BOV_DIR = Path.home() / ".bov"
ALWAYS_PATH = BOV_DIR / "always.json"
OPENCODE_DB = Path.home() / ".local/share/opencode/opencode.db"
LOCAL_COST_DAYS = 7
BAR_MIN_WIDTH = 64
RESET_MIN_WIDTH = 84
BAR_CELLS = 10
CURSOR_MAX_AGE_SECONDS = 300
CURSOR_STEP_TIMEOUT_SECONDS = 30
# Erst wenn dieser Text in der Befehlsliste steht, wird Enter gedrückt: so geht nie ein Prompt an ein Modell.
CURSOR_USAGE_HINT = "Show plan and on-demand usage"

# id -> (Name, 256-Farbe des Namens)
PROVIDERS = {
    "claude": ("CLAUDE", 208),
    "cursor": ("CURSOR", 141),
    "codex": ("CODEX", 43),
    "agy": ("AGY", 33),
    "lokal": ("LOKAL", 250),
}
HELPER_COMMANDS = ("agy", "agy-job", "cursor-agent", "codex", "opencode", "ollama")
HEREDOC_PATTERN = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1[^\n]*\n.*?^[ \t]*\2[ \t]*$", re.M | re.S)
# Eigene Hilfsaufrufe zählen nicht als Nutzung.
OWN_QUERIES = ("-p /usage", "agy usage", "cursor-agent about", "bov-cursorq")


class Use(NamedTuple):
    provider: str
    detail: str  # claude: Konfig-Ordner, lokal: "ollama <modell>" oder "opencode"
    cwd: str = ""


class Counter(NamedTuple):
    label: str
    percent: int
    reset: str = ""


class Row(NamedTuple):
    label: str
    values: list[Counter] | str


def classify(args: str, cwd: str = "", environ: dict[str, str] | None = None) -> Use | None:
    if any(query in args for query in OWN_QUERIES):
        return None
    words = args.split()
    if not words:
        return None
    heads = [os.path.basename(word) for word in words[:2]]
    if heads[0] == "claude" or "/claude/versions/" in words[0]:
        return Use("claude", (environ or {}).get("CLAUDE_CONFIG_DIR") or str(modules.CLAUDE_HOME), cwd)
    if "cursor-agent" in " ".join(words[:2]):
        return Use("cursor", "", cwd)
    if "agy" in heads:
        return Use("agy", "", cwd)
    if "codex" in heads:
        return Use("codex", "", cwd)
    if "opencode" in heads:
        return Use("lokal", "opencode", cwd)
    if heads[0] == "ollama" and len(words) > 2 and words[1] == "run":
        return Use("lokal", f"ollama {words[2]}", cwd)
    return None


def classify_command(command: str, cwd: str = "") -> list[Use]:
    """Helfer-Aufrufe in einem Bash-Befehl; erkennt auch kurze und losgelöst gestartete."""
    # Eingebettete Texte (Heredocs) und Kommentarzeilen sind keine Aufrufe.
    command = HEREDOC_PATTERN.sub("\n", command)
    command = re.sub(r"(?m)^\s*#.*$", "", command).replace("\\\n", " ")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    try:
        tokens = list(lexer)  # mehrzeilige Zeichenketten bleiben ein Wort
    except ValueError:
        return []
    found: list[Use] = []
    words: list[str] = []
    for token in [*tokens, ";"]:
        if token and set(token) <= set(";&|()\n"):
            while words and (words[0] in ("nohup", "setsid", "env", "time", "timeout") or "=" in words[0] or words[0][:1].isdigit()):
                words.pop(0)
            if words and not {"--help", "-h", "--version", "usage", "about", "status", "models", "list", "stats"} & set(words[1:3]):
                head = os.path.basename(words[0])
                # nur wenn das Werkzeug selbst aufgerufen wird; claude läuft ohnehin als eigene Session
                use = classify(" ".join(["agy" if head == "agy-job" else head, *words[1:]]), cwd) if head in HELPER_COMMANDS else None
                if use and use not in found:
                    found.append(use)
            words = []
        else:
            words.append(token)
    return found


def transcript_uses(path: Path, offset: int, since: float, cwd: str = "") -> tuple[list[Use], int]:
    """Neue Zeilen ab offset; Aufrufe vor 'since' (ältere Gespräche) zählen nicht."""
    found: list[Use] = []
    try:
        status = path.stat()
        if status.st_mtime < since:  # seither unverändert: große alte Verläufe gar nicht erst lesen
            return found, status.st_size
        with path.open("rb") as handle:
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):  # wird gerade geschrieben
                    break
                offset += len(raw)
                if b'"Bash"' not in raw:
                    continue
                try:
                    entry = json.loads(raw)
                    if datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp() < since:
                        continue
                    for block in entry["message"]["content"]:
                        if block.get("type") == "tool_use" and block.get("name") == "Bash":
                            found += classify_command(str(block["input"]["command"]), entry.get("cwd") or cwd)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        pass
    return found, offset


def scan_helpers(pane_by_pid: dict[int, str], keys: dict[str, str], found: dict[str, list[Use]]) -> None:
    path = BOV_DIR / f"scan-{modules.resolve_socket_name()}.json"
    try:
        state = json.loads(path.read_text())
        since, offsets = dict(state["since"]), dict(state["offset"])
    except (OSError, ValueError, KeyError, TypeError):
        since, offsets = {}, {}
    since = {key: since.get(key, time.time() - 60) for key in keys.values()}
    for session in modules.load_live_sessions():
        key = keys.get(pane_by_pid.get(session.process_id) or "")
        if not key:
            continue
        for main in modules.find_transcripts(session.session_uuid):
            for transcript in [main, *main.with_suffix("").glob("subagents/*.jsonl")]:
                uses, offsets[str(transcript)] = transcript_uses(transcript, offsets.get(str(transcript), 0), since[key])
                if uses:
                    found.setdefault(key, []).extend(uses)
    BOV_DIR.mkdir(exist_ok=True)
    path.write_text(json.dumps({"since": since, "offset": offsets}))


def read_environ(pid: int) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
    except OSError:
        return {}
    return dict(item.split("=", 1) for item in raw.split("\0") if "=" in item)


def pane_keys() -> dict[str, str]:
    """Pane-Name -> Kennung, die mit dem Schließen der Session verschwindet."""
    output = subprocess.run(
        ["tmux", "-L", modules.resolve_socket_name(), "list-panes", "-a", "-F", "#{@bov_name}\t#{pane_id}:#{pane_pid}"],
        capture_output=True, text=True, timeout=5,
    ).stdout
    pairs = (line.split("\t", 1) for line in output.splitlines() if "\t" in line)
    return {name: key for name, key in pairs if name}  # namenlose Panes würden fremde Sessions einsammeln


def remember(found: dict[str, list[Use]], alive: set[str]) -> list[Use]:
    """Einmal gesehene Anbieter bleiben, bis die Session geschlossen wird, die sie aufgerufen hat."""
    path = BOV_DIR / f"seen-{modules.resolve_socket_name()}.json"
    try:
        stored = {key: [Use(*item) for item in items] for key, items in json.loads(path.read_text()).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        stored = {}
    merged = {key: list(dict.fromkeys([*stored.get(key, []), *found.get(key, [])])) for key in alive}
    merged = {key: uses for key, uses in merged.items() if uses}
    if merged != stored:
        BOV_DIR.mkdir(exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}")
        temporary.write_text(json.dumps(merged))
        temporary.replace(path)
    return list(dict.fromkeys(use for uses in merged.values() for use in uses))


def detect_uses() -> list[Use]:
    pane_by_pid = modules.map_pids_to_pane_names()
    keys = pane_keys() if pane_by_pid else {}
    if not keys:  # tmux nicht erreichbar: Gemerktes nicht löschen
        return []
    ps = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=5).stdout
    found: dict[str, list[Use]] = {}
    for line in ps.splitlines():
        raw_pid, _, args = line.strip().partition(" ")
        if not raw_pid.isdigit() or int(raw_pid) not in pane_by_pid:
            continue
        pid = int(raw_pid)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = ""
        use = classify(args.strip(), cwd, read_environ(pid))
        key = keys.get(pane_by_pid[pid])
        if use and key:
            found.setdefault(key, []).append(use)
    BOV_DIR.mkdir(exist_ok=True)
    with (BOV_DIR / "seen.lock").open("w") as lock:  # Leiste, Kästchen-Takt und Status-Fenster laufen gleichzeitig
        fcntl.flock(lock, fcntl.LOCK_EX)
        scan_helpers(pane_by_pid, keys, found)
        return remember(found, set(keys.values()))


def read_always() -> list[str]:
    try:
        data = json.loads(ALWAYS_PATH.read_text())
    except (OSError, ValueError):
        return []
    return [item for item in data if item in PROVIDERS] if isinstance(data, list) else []


def toggle_always(provider: str) -> bool:
    chosen = read_always()
    is_on = provider not in chosen
    chosen = [*chosen, provider] if is_on else [item for item in chosen if item != provider]
    BOV_DIR.mkdir(exist_ok=True)
    ALWAYS_PATH.write_text(json.dumps(chosen))
    return is_on


def account_name(config_dir: str) -> str:
    path = Path(config_dir)
    if path == modules.CLAUDE_HOME:
        return "standard"
    return path.name.lstrip(".").removeprefix("claude-") or path.name


def claude_rows(config_dir: str) -> Row:
    name = account_name(config_dir)
    if Path(config_dir) == modules.CLAUDE_HOME:
        data = modules.read_cached_limits()
    else:
        slug = re.sub(r"[^A-Za-z0-9_-]", "_", config_dir)
        data = modules.read_cached_limits(cache_path=BOV_DIR / f"limits-{slug}.json", config_dir=config_dir)
    counters = [Counter(label, data[key][0], data[key][1]) for key, label in modules.USAGE_LABELS if key in data]
    return Row(name, counters or "wird geladen…")


def claude_dirs(uses: list[Use], always: list[str]) -> list[str]:
    dirs = {use.detail for use in uses if use.provider == "claude"}
    return sorted(dirs | ({str(modules.CLAUDE_HOME)} if "claude" in always else set()))


def collect_claude(uses: list[Use], always: list[str]) -> list[Row]:
    return [claude_rows(config_dir) for config_dir in claude_dirs(uses, always)]


def format_claude_limits(rows: list[Row]) -> str:
    """Kurzform für die untere Leiste; ohne Claude-Nutzung leer."""
    parts = []
    for row in rows:
        if not isinstance(row.values, str):
            text = " · ".join(f"{counter.label} {counter.percent}%" for counter in row.values)
            parts.append(text if len(rows) == 1 else f"{row.label} {text}")
    return " / ".join(parts)


def parse_cursor(screen: str) -> list[list]:
    """Bildschirm von Cursors /usage -> [[Zeile, [[Zähler, Prozent, Rückstellung]] oder Text]]."""
    reset = re.search(r"Resets\s+([^│\n]+?)\s*$", screen, re.M)
    counters = []
    for source, label in (("Included", "gesamt"), ("Auto", "intern/Auto"), ("API", "extern/API")):
        hit = re.search(rf"^\W*{source}\s+(\d+(?:[.,]\d+)?)% used", screen, re.M)
        if hit:
            counters.append([label, round(float(hit[1].replace(",", "."))), reset[1] if reset and not counters else ""])
    if not counters:
        return []
    rows: list[list] = [["enthalten", counters]]
    extra = re.search(r"^\W*On-Demand\s+(\$[\d.,]+)", screen, re.M)
    if extra:
        rows.append(["nach Bedarf", extra[1]])
    return rows


def query_cursor_screen(folder: Path) -> str:
    """Cursor in einem unsichtbaren eigenen tmux öffnen, /usage lesen, wieder schließen."""
    socket = f"bov-cursorq-{os.getpid()}"
    environment = {key: value for key, value in os.environ.items() if key not in ("TMUX", "TMUX_PANE")}

    def run_tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-L", socket, *args], capture_output=True, text=True, timeout=10, env=environment).stdout

    def wait_for(*needles: str) -> str:
        deadline = time.time() + CURSOR_STEP_TIMEOUT_SECONDS
        while time.time() < deadline:
            screen = run_tmux("capture-pane", "-p", "-J")
            if any(needle in screen for needle in needles):
                return screen
            time.sleep(1)
        raise TimeoutError(needles[0])

    # Bestätigt wird "Ordner vertrauen" nur für diesen eigenen, leeren Ordner.
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise OSError(f"{folder} ist nicht leer")
    try:
        run_tmux("-f", "/dev/null", "new-session", "-d", "-x", "150", "-y", "45", "-c", str(folder), "cursor-agent")
        if "Workspace Trust Required" in wait_for("Workspace Trust Required", "→ "):
            run_tmux("send-keys", "a")
            deadline = time.time() + CURSOR_STEP_TIMEOUT_SECONDS
            while "Workspace Trust Required" in run_tmux("capture-pane", "-p") and "→ " not in run_tmux("capture-pane", "-p"):
                if time.time() > deadline:
                    raise TimeoutError("trust")
                time.sleep(1)
        wait_for("→ ")
        time.sleep(2)
        run_tmux("send-keys", "-l", "/usage")
        wait_for(CURSOR_USAGE_HINT)
        run_tmux("send-keys", "Enter")
        wait_for("% used")
        time.sleep(1)
        return run_tmux("capture-pane", "-p", "-J")
    finally:
        run_tmux("kill-server")


def refresh_cursor() -> None:
    try:
        rows = parse_cursor(query_cursor_screen(BOV_DIR / "cursor-abfrage"))
    except (OSError, subprocess.SubprocessError, TimeoutError):
        rows = []
    BOV_DIR.mkdir(exist_ok=True)
    (BOV_DIR / "cursor.json").write_text(json.dumps({"t": time.time(), "rows": rows}))


def cursor_rows() -> list[Row]:
    data = modules.read_cached(BOV_DIR / "cursor.json", [__file__, "refresh-cursor"], CURSOR_MAX_AGE_SECONDS)
    if "rows" not in data:
        return [Row("Kontingent", "wird geladen…")]
    return [
        Row(label, values if isinstance(values, str) else [Counter(*item) for item in values])
        for label, values in data["rows"]
    ] or [Row("Kontingent", "unbekannt")]


def parse_agy(payload: str) -> list[list]:
    groups = json.loads(payload)["command"]["data"]["groups"]
    rows = []
    for group in groups:
        counters = []
        for bucket in sorted(group["buckets"], key=lambda item: item["window"] != "5h"):
            reset = bucket.get("reset_time", "")
            counters.append([
                "5h" if bucket["window"] == "5h" else "Woche",
                round(100 * (1 - bucket["remaining_fraction"])),  # agy meldet den REST
                "" if reset.startswith("1970") else reset[5:16].replace("T", " ") + "Z",
            ])
        rows.append([group["name"].replace(" Models", "").replace(" models", "").replace(" and ", "/"), counters])
    return rows


def refresh_agy() -> None:
    output = subprocess.run(
        ["agy", "usage", "--output-format", "json"], capture_output=True, text=True,
        timeout=modules.USAGE_CMD_TIMEOUT_SECONDS, cwd=str(BOV_DIR),
    ).stdout
    rows = parse_agy(output)
    (BOV_DIR / "agy.json").write_text(json.dumps({"t": time.time(), "rows": rows}))


def agy_rows() -> list[Row]:
    data = modules.read_cached(BOV_DIR / "agy.json", [__file__, "refresh-agy"])
    if "rows" not in data:
        return [Row("Kontingent", "wird geladen…")]
    return [Row(label, [Counter(*item) for item in counters]) for label, counters in data["rows"]]


def opencode_rows(cwds: list[str], include_all: bool) -> list[Row]:
    """Nur Tabelle 'session' lesen: die Datenbank enthält daneben Zugangsdaten."""
    since = int((time.time() - LOCAL_COST_DAYS * 86400) * 1000)
    try:
        database = sqlite3.connect(f"file:{OPENCODE_DB}?mode=ro", uri=True, timeout=1)
        try:
            wanted = set()
            for cwd in cwds:
                hit = database.execute(
                    "select model from session where directory=? and model is not null order by time_updated desc limit 1", (cwd,)
                ).fetchone()
                if hit:
                    wanted.add(hit[0])
            totals = database.execute(
                "select model, sum(cost), sum(tokens_input + tokens_output) from session "
                "where model is not null and time_updated >= ? group by model", (since,)
            ).fetchall()
        finally:
            database.close()
    except sqlite3.Error:
        return [Row("opencode", "unbekannt")]
    sums: dict[str, list[float]] = {}
    shown = set()
    for raw_model, cost, tokens in totals:
        try:
            name = str(json.loads(raw_model)["id"])
        except (ValueError, KeyError, TypeError):
            name = str(raw_model)
        entry = sums.setdefault(name, [0.0, 0])
        entry[0] += cost or 0
        entry[1] += tokens or 0
        if include_all or raw_model in wanted:
            shown.add(name)
    rows = [
        Row(f"opencode · {modules.CONTROL_CHARS_PATTERN.sub('', name)}",
            (f"${sums[name][0]:.2f}" if sums[name][0] else f"{round(sums[name][1] / 1000)}k Token, keine Kosten gemeldet")
            + f" ({LOCAL_COST_DAYS} T)")
        for name in sorted(shown)
    ]
    return rows or ([Row("opencode", "noch keine Daten")] if cwds else [])


def codex_homes() -> list[Path]:
    homes = [os.environ.get("CODEX_HOME", ""), str(Path.home() / ".codex"), str(Path.home() / "snap/codex/current")]
    return [Path(home) for home in homes if home]


def codex_rows() -> list[Row]:
    """Letzte von Codex selbst gespeicherte Limits; ohne Nutzung gibt es keine."""
    files = [path for home in codex_homes() for path in home.glob("sessions/*/*/*/rollout-*.jsonl")]
    for path in sorted(files, key=lambda item: item.name, reverse=True)[:5]:
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            if '"rate_limits"' not in raw:
                continue
            try:
                limits = json.loads(raw)["payload"]["rate_limits"]
                counters = [
                    Counter("5h" if item["window_minutes"] <= 300 else "Woche", round(item["used_percent"]),
                            time.strftime("%d.%m. %H:%M", time.localtime(item["resets_at"])) if item.get("resets_at") else "")
                    for item in (limits.get("primary"), limits.get("secondary")) if item
                ]
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
                continue
            if counters:
                return [Row("Limit", counters)]
    return [Row("Limit", "noch keine Daten von Codex")]


def collect(uses: list[Use], always: list[str]) -> dict[str, list[Row]]:
    by_provider: dict[str, list[Use]] = {}
    for use in uses:
        by_provider.setdefault(use.provider, []).append(use)
    result: dict[str, list[Row]] = {}
    for provider in PROVIDERS:
        active = by_provider.get(provider, [])
        if not active and provider not in always:
            continue
        if provider == "claude":
            result[provider] = collect_claude(active, always)
        elif provider == "agy":
            result[provider] = agy_rows()
        elif provider == "cursor":
            result[provider] = cursor_rows()
        elif provider == "codex":
            result[provider] = codex_rows()
        else:
            rows = [Row(name.replace(" ", " · ", 1), "keine Kosten gemeldet")
                    for name in sorted({use.detail for use in active if use.detail.startswith("ollama ")})]
            cwds = [use.cwd for use in active if use.detail == "opencode"]
            if cwds or provider in always:
                rows += opencode_rows(cwds, provider in always)
            if rows:
                result[provider] = rows
    return result


def render(blocks: dict[str, list[Row]], width: int, use_color: bool) -> str:
    def paint(code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if use_color else text

    def counter_text(counter: Counter) -> str:
        percent = counter.percent
        code = "31" if percent >= modules.USAGE_CRITICAL_THRESHOLD else "33" if percent >= modules.USAGE_WARNING_THRESHOLD else "32"
        text = f"{counter.label} {paint(code, f'{percent:3d}%')}"
        if width >= BAR_MIN_WIDTH:
            filled = min(BAR_CELLS, round(percent * BAR_CELLS / 100))
            text += " " + paint(code, "█" * filled) + "░" * (BAR_CELLS - filled)
        if width >= RESET_MIN_WIDTH and counter.reset:
            text += f" bis {modules.CONTROL_CHARS_PATTERN.sub('', counter.reset)}"
        return text

    lines: list[str] = []
    for provider, rows in blocks.items():
        name, color = PROVIDERS[provider]
        lines.append(paint(f"1;38;5;{color}", name))
        label_width = max(len(row.label) for row in rows)
        for row in rows:
            if isinstance(row.values, str):
                lines.append(f"  {row.label:{label_width}}  {row.values}")
            elif width >= RESET_MIN_WIDTH:  # breit: ein Zähler pro Zeile, damit Rückstellzeiten passen
                for index, counter in enumerate(row.values):
                    lines.append(f"  {row.label if not index else '':{label_width}}  {counter_text(counter)}")
            elif width >= BAR_MIN_WIDTH:
                lines.append(f"  {row.label:{label_width}}  " + "  ".join(map(counter_text, row.values)))
            else:
                lines.append(f"  {row.label:{label_width}}  " + " · ".join(map(counter_text, row.values)))
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.argv[1:] == ["refresh-agy"]:
        refresh_agy()
    elif sys.argv[1:] == ["refresh-cursor"]:
        refresh_cursor()
    else:
        print(render(collect(detect_uses(), read_always()), 100, sys.stdout.isatty()) or "kein Verbraucher aktiv")
