# better-overview (`bov`)

[English](README.md) | **Deutsch**

Ein tmux-Starter, mit dem mehrere KI-CLI-Sessions (Claude Code, Gemini CLI, Codex, Shells, Test-Runner) thematisch gruppiert in einem Terminal laufen.

![Norton-Theme, Backend-Verbund mit 4 CLI-Sessions](docs/screenshots/01-norton-workspace.png)

## Was `bov` macht

Wer mehrere CLI-Agenten parallel in getrennten Terminal-Tabs laufen hat, verliert schnell den Überblick darüber, welche Session gerade arbeitet, wartet oder fertig ist. `bov` fasst Sessions in thematischen Verbünden auf einem eigenen tmux-Server (`tmux -L bov`) zusammen und lässt dein normales tmux komplett in Ruhe.

- `bov` baut nur das Layout auf und beendet sich danach. tmux rendert direkt, ohne dass ein Wrapper im Ein- oder Ausgabestrom hängt.
- Geschrieben in Python 3.11+ nur mit der Standardbibliothek. Es werden keine externen Python-Pakete gebraucht.
- Funktioniert mit jedem Terminal-Programm: Claude Code, Gemini CLI, Codex, bash/zsh, Logs, Dev-Server.
- Sessions wählst du selbst aus (per Config, `bov add` oder `bov grab`). Nichts wird ungefragt übernommen.
- Eingebaute Info-Felder (nur lesend) zeigen live den Zustand laufender Claude-Code-Sessions (`busy`/`idle`, Kontextfüllung in %, 5h-/Wochenlimit) sowie Gespräche zwischen Agenten.
- Ohne Config-Datei startet `bov` eine kurze geführte Einrichtung.

## Aufbau

```text
┌─ Terminal ──────────────────────────────────────────────────────────┐
│ ┌ Verbund "Backend" ────────────────┐ ┌ Verbund "Frontend" ───────┐ │
│ │ ┌ claude: api ┐ ┌ claude: tests ┐ │ │ ┌ claude: ui ───────────┐ │ │
│ │ └─────────────┘ └───────────────┘ │ │ └───────────────────────┘ │ │
│ │ ┌ gemini: rev ┐ ┌ shell: logs   ┐ │ │ ┌ Agenten-Chat (Modul)  ┐ │ │
│ │ └─────────────┘ └───────────────┘ │ │ └───────────────────────┘ │ │
│ └───────────────────────────────────┘ └───────────────────────────┘ │
│ [ Menü ] 1:Backend* 2:Frontend         2 busy, 1 idle · 5h 18%      │
└─────────────────────────────────────────────────────────────────────┘
  Session = CLI-Prozess oder Modul | Verbund = tmux-Fenster | Theme = Rahmen & Farben
```

Technische Details stehen in [docs/architecture.md](docs/architecture.md).

## Voraussetzungen & Installation

- Linux oder Windows mit WSL2 (eine eigene Lösung für Windows ohne tmux wird später geprüft)
- `tmux` ab Version 3.2 (ab 3.7 für das anklickbare Unteragenten-Kästchen oben rechts)
- Python ab Version 3.11
- Optional (nur Linux, experimentell): `reptyr` und `gdb`, wenn `bov grab` laufende Sessions ohne Neustart umziehen soll

### Option 1: Klonen und verlinken

```bash
git clone https://github.com/GigaOaxl/better-overview.git
cd better-overview
ln -s "$PWD/bov.py" ~/.local/bin/bov    # ~/.local/bin muss im PATH sein
bov
```

### Option 2: Installation mit `pipx` oder `uv`

```bash
pipx install git+https://github.com/GigaOaxl/better-overview.git
# oder
uv tool install git+https://github.com/GigaOaxl/better-overview.git
```

**Hinweis für Windows-Nutzer:** Installiere [WSL2](https://learn.microsoft.com/de-de/windows/wsl/install) (z. B. Ubuntu), installiere tmux per `sudo apt install tmux` und nutze `bov` im WSL2-Terminal. Da `bov` direkt auf tmux und Linux-/POSIX-Prozessschnittstellen aufsetzt, gibt es aktuell keine eigenständige Windows-`.exe`.

## Schnellstart

Einfach `bov` ohne Argumente ausführen:
- Läuft bereits ein `bov`-Server, verbindet sich das Terminal direkt wieder damit.
- Existiert `./bov.toml` oder `~/.bov/bov.toml`, wird dieses Layout gestartet.
- Sonst führt dich eine kurze Abfrage durch das Holen laufender Claude-Sessions oder Starten neuer Sessions.

Mausbedienung ist aktiv (Klicken wechselt das Feld, Mausrad scrollt). Das Menü öffnest du jederzeit per Klick unten links auf "Menü anklicken", mit `F1` oder mit `Strg+b` gefolgt von `m`.

```bash
bov                         # wieder verbinden, bov.toml laden oder Einrichtung starten
bov grab                    # laufende Claude-Sessions auswählen und in bov holen
bov add <name> <cmd>        # neue Session im aktiven Verbund öffnen
bov layout <grid>           # Layout des aktiven Verbunds wechseln
bov drop <name>             # Session-Feld schließen und entfernen
bov stop                    # bov-Server beenden
```

## Snap-Grids

Mit `layout = "quad"` in der Config oder live per `bov layout <verbund> <grid>` ordnet `bov` deine Panes in festen Rastern an. Bei Terminal-Resize oder wenn Sessions dazukommen bzw. enden, passt sich das Layout automatisch an. Manuell mit der Maus verschobene Grenzen bleiben bei Terminal-Größenänderungen erhalten, bis sich die Pane-Anzahl ändert oder du wieder ein Grid wählst.

```text
full        half        left-wide   right-wide  thirds      center
[   1   ]   [ 1 | 2 ]   [ 1  | 2]   [1 |  2 ]   [1|2|3]     [1| 2 |3]

main-left   main-right  quad        sixer       nine
[ 1 |2]     [2| 1 ]     [1|3]       [1|3|5]     [1|4|7]
[   |3]     [3|   ]     [2|4]       [2|4|6]     [2|5|8]
                                                [3|6|9]
```

Die eingebauten tmux-Presets funktionieren ebenfalls: `tiled` (Standard), `even-horizontal`, `even-vertical`, `main-horizontal`, `main-vertical`.

| `quad` (4 Sessions) | `main-left` (3 Sessions) | `sixer` (6 Sessions) |
|---|---|---|
| ![quad](docs/screenshots/03-grid-quad.png) | ![main-left](docs/screenshots/03-grid-main-left.png) | ![sixer](docs/screenshots/03-grid-sixer.png) |

## Eingebaute Module

Statt `cmd` kann eine Session ein `type`-Feld angeben, um ein lesendes Info-Fenster zu starten:

| `type` | Anzeige |
|---|---|
| `chat` | Verlauf von Nachrichten zwischen Claude-Sessions (`SendMessage`), inkrementell aus `~/.claude/projects/*/*.jsonl` gelesen und zwischen Sender und Empfänger dedupliziert. Tasten: `Hoch/Runter` wählen, `Enter` auf-/zuklappen, `e` alle umschalten, `q` beenden. |
| `status` | Live-Liste laufender Claude-Code-Sessions (`busy`/`idle`), Kontextfüllung in %, Verbundname und der [Verbrauch je Anbieter](#verbrauch-je-anbieter-und-unteragenten). Passt seine Pane-Größe automatisch an den Inhalt an. |

```toml
[[verbund.session]]
name = "Agenten-Chat"
type = "chat"

[[verbund.session]]
name = "Status"
type = "status"
```

![Agenten-Chat und Status-Modul](docs/screenshots/04-chat-and-status.png)

*(Demo-Screenshot mit fiktiven Nachrichten und Session-Daten. Das lokale Dateiformat von Claude Code ist beobachtet, nicht offiziell dokumentiert; unbekannte oder defekte Zeilen werden übersprungen.)*

## Verbrauch je Anbieter und Unteragenten

![Verbrauch je Anbieter und Unteragenten-Kästchen](docs/screenshots/05-usage-and-subagents.png)

*(Demo-Screenshot mit erfundenen Zahlen, tmux 3.8.)*

Das `status`-Fenster zeigt den Verbrauch der Anbieter, die eine Session in `bov` gerade nutzt: Claude (auch mehrere Konten), Cursor (alle 5 Minuten per `/usage` in einem unsichtbaren Fenster gelesen), Codex (aus seinen eigenen Sitzungsdateien, sobald er Limits gespeichert hat), Antigravity (`agy usage`) und lokale Modelle. Von einer Session aufgerufene Helfer bleiben stehen, bis diese Session geschlossen wird. Im Menü "Verbrauch immer anzeigen" (oder `bov always <anbieter>`) wird ein Anbieter dauerhaft eingeblendet.

**Sessions tauschen:** Feld anklicken und `F2` drücken (Name wird gelb markiert), dann ein anderes Feld anklicken und `F2` drücken: die beiden tauschen die Plätze (wie `bov swap`). Abbrechen: `F2` im markierten Feld oder `Umschalt+F2` irgendwo. Getauscht wird nur innerhalb eines Verbunds. Steht die Namenszeile unten (tmux unter 3.7), geht statt `F2` auch ein Klick auf die Titelzeile.

Laufen in einer Session Claude-Unteragenten, steht `+N Unteragenten` in ihrer Rahmenzeile; Klick (oder `Strg+b u`) öffnet ein Nur-Lese-Fenster. Ab tmux 3.7 sitzt das Kästchen oben rechts und nur das Kästchen ist anklickbar. Älteres tmux zeigt die Rahmenzeile unten, dort ist die ganze Zeile klickbar (eine senkrechte Trennlinie zählt zur Session links davon).

## Laufende Sessions übernehmen (`bov grab` & `adopt.py`)

`bov grab` liest laufende Claude-Code-Sessions aus `~/.claude/sessions` aus und holt ausgewählte Sessions nach `bov`:

1. **Standardmodus (funktioniert überall):** Beendet die alte Session sauber mit `SIGTERM` und setzt exakt dieselbe Unterhaltung im `bov`-Feld mit `claude --resume` fort.
2. **Umzug ohne Beenden (`adopt.py`, optional, nur Linux):** Zieht den laufenden Prozess ohne Neustart in ein `bov`-Pane um und hängt das alte Terminal als gespiegeltes Fenster an dasselbe Feld. Schließt du das alte Fenster, läuft die Session in `bov` normal weiter.

> [!WARNING]
> **Sicherheitshinweis für `reptyr` + `gdb` (optional):**
> Der Umzug ohne Beenden braucht Linux-`ptrace`-Rechte:
> ```bash
> sudo apt install reptyr gdb
> sudo setcap cap_sys_ptrace=ep "$(readlink -f /usr/bin/reptyr)"
> sudo setcap cap_sys_ptrace=ep "$(readlink -f /usr/bin/gdb)"
> ```
> `cap_sys_ptrace=ep` auf `/usr/bin/gdb` umgeht Yama-`ptrace_scope`-Beschränkungen für deinen Benutzer. Aktiviere das nur, wenn dir dieser Kompromiss bewusst ist. Außerdem trägt `adopt.py` Bun/Node-`epoll`-Anmeldungen im Speicher nach; nach größeren Claude-Code-Updates sollte das erneut geprüft werden. Ohne `reptyr`/`gdb` nutzt `bov grab` automatisch den Fallback über `claude --resume`.

## Haupt-Session (`bov send` / `bov read`)

Optional kannst du eine Haupt-Session konfigurieren, die andere Sessions per CLI ansteuern darf (per Config oder von außerhalb von `bov` mit `bov lead`):

```toml
[control]
lead = "claude: api"
targets = ["claude: tests", "gemini: review"]   # optionale Allowlist
```

```bash
bov send "claude: tests" "Bitte Auth-Tests ausführen"
bov read "claude: tests" 40
```

Eingebaute Prüfungen (immer aktiv, keine Ausnahme-Schalter):

1. Ohne `[control]` oder explizites `bov lead` von außerhalb von `bov` ist alles gesperrt.
2. Prüft sowohl tmux-Socket/Pane-ID als auch den Prozessbaum über `/proc`. Gefälschte `TMUX`/`TMUX_PANE`-Variablen oder ein neu angelegtes Pane mit gleichem Namen bekommen keine Rechte.
3. Jeder gesendete Text erhält das Präfix `[bov lead <name>] `, damit das Ziel erkennen kann, dass die Nachricht von einer anderen Session kommt.
4. Bestätigungsartige Texte (`y`, `yes`, `ja`, `1`, `ok`, `Enter`, Steuerzeichen, mehrere Zeilen) werden blockiert. Wirken die letzten 15 Zeilen im Ziel wie eine Berechtigungsabfrage (`Do you want to`, `(y/n)`, `Esc to cancel` usw.), wird nichts gesendet.
5. Jede erlaubte und abgelehnte Aktion wird mit escapten Feldern in `~/.bov/control.log` protokolliert.

Die genauen Grenzen dieses Schutzmodells stehen in [docs/security.md](docs/security.md).

## Konfiguration

Kopiere [bov.beispiel.toml](bov.beispiel.toml) (oder [bov.example.toml](bov.example.toml)) nach `./bov.toml` oder `~/.bov/bov.toml`:

```toml
theme = "norton"   # ascii | norton
border = "top"     # auto | top | bottom: Lage der Namenszeile (auto: je nach tmux-Version)
status = true      # Zustand laufender Claude-Sessions in der Statuszeile anzeigen

[[verbund]]
name = "Backend"
layout = "quad"

[[verbund.session]]
name = "claude: api"
cmd = "claude --resume api"

[[verbund.session]]
name = "Agenten-Chat"
type = "chat"
```

## Befehle

| Befehl | Beschreibung |
|---|---|
| `bov` | Wieder verbinden, `bov.toml` / `~/.bov/bov.toml` laden oder Einrichtung starten |
| `bov start [datei.toml] [--detach]` | Aus einer bestimmten Config-Datei starten (optional im Hintergrund) |
| `bov grab` | Laufende Claude-Code-Sessions auswählen und übernehmen oder fortsetzen |
| `bov add [verbund] <name> <cmd>` | Session im aktiven oder benannten Verbund anlegen (Verbund wird bei Bedarf erstellt) |
| `bov drop <name>` | Session-Feld entfernen (beendet den Server, wenn das letzte Feld schließt) |
| `bov layout [verbund] <grid>` | Snap-Grid oder tmux-Preset zur Laufzeit wechseln |
| `bov move <name> <verbund>` | Session in anderen Verbund verschieben (wird bei Bedarf erstellt) |
| `bov swap <a> <b>` | Positionen zweier Sessions tauschen |
| `bov theme [ascii\|norton]` | Theme anzeigen oder zur Laufzeit wechseln |
| `bov lead [<name> [ziele...] \| --off]` | Haupt-Session anzeigen, setzen oder abschalten (nur außerhalb von `bov`) |
| `bov send <name> <text> [--no-enter]` | Text an Ziel-Pane senden (nur aus der Haupt-Session) |
| `bov read <name> [zeilen]` | Letzte `N` Zeilen (1 bis 500, Standard 40) einer Session lesen (nur Haupt-Session) |
| `bov status` | Aktuellen Zustand laufender Claude-Code-Sessions ausgeben |
| `bov always [claude\|cursor\|codex\|agy\|lokal]` | Dauerhaft angezeigte Anbieter ansehen oder umschalten |
| `bov stop` | Den `bov`-tmux-Server beenden |
| `bov help` | Befehlsübersicht anzeigen |

Umgebungsvariablen:
- `BOV_SOCK`: eigener tmux-Socket-Name (Standard: `bov`)
- `BOV_HOME`: eigener Ordner für Zustand und Logs (Standard: `~/.bov`)

## Themes

| `norton` (doppelte Cyan/Gelb-Rahmen) | `ascii` (reine ASCII-Rahmen) |
|---|---|
| ![Norton-Theme](docs/screenshots/01-norton-workspace.png) | ![ASCII-Theme](docs/screenshots/02-ascii-workspace.png) |

## Tests & Doku

Testsuite ausführen (gegen ein echtes, isoliertes tmux, das danach selbst aufräumt):

```bash
python3 -m unittest discover -s tests
```

Weitere Doku:
- [docs/architecture.md](docs/architecture.md): Module, Grid-Berechnung, Hooks, Transkript-Parser, `adopt.py`
- [docs/security.md](docs/security.md): Prüfungen der Haupt-Session, `adopt.py`-Risiken, Grenzen
- [docs/prd.md](docs/prd.md): Projektumfang und weitere Ideen
- [README.md](README.md): English documentation

## Lizenz

Alle Rechte vorbehalten (Free to Use). Vollständiger Text in [LICENSE](LICENSE).

Du darfst `better-overview` kostenlos für deine eigene persönliche oder interne Nutzung herunterladen, installieren und ausführen. Das Verändern, Erweitern, Weiterverbreiten oder Veröffentlichen von Forks ohne schriftliche Zustimmung des Autors ist nicht gestattet.
