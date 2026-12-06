"""Verbrauchs-Anzeige und Unteragenten: reine Logik mit Beispieldaten."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bov
import modules
import subagents
import usage

LIMITS = {"t": time.time(), "session": [2, "Dec 5, 2:10am"], "week": [91, ""]}
AGY = json.dumps({"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
    {"window": "weekly", "remaining_fraction": 0.07, "reset_time": "2026-12-08T12:04:30Z"},
    {"window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"}]}]}}})


class Basis(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        for target, name, value in ((usage, "BOV_DIR", self.home), (usage, "ALWAYS_PATH", self.home / "always.json"),
                                    (usage, "OPENCODE_DB", self.home / "opencode.db"),
                                    (usage, "codex_homes", lambda: [self.home / "codex"])):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # frischer Cache: Tests öffnen nie ein echtes Cursor-Fenster
        (self.home / "cursor.json").write_text(json.dumps({"t": time.time(), "rows": []}))
        patcher = mock.patch.object(modules, "read_cached_limits", return_value=LIMITS)
        patcher.start()
        self.addCleanup(patcher.stop)


class Verbrauch(Basis):
    def test_erkennung(self):
        kinds = {"claude --resume x": "claude", "/home/u/.local/share/claude/versions/2.1": "claude",
                 "node /usr/bin/cursor-agent": "cursor", "agy": "agy", "codex": "codex",
                 "ollama run llama3.1:8b": "lokal", "opencode": "lokal"}
        for args, provider in kinds.items():
            self.assertEqual(usage.classify(args).provider, provider, args)
        for args in ("bash", "ollama serve", "claude -p /usage --no-session-persistence", "agy usage --output-format json", "vim claude.md"):
            self.assertIsNone(usage.classify(args), args)

    def test_nur_genutzte_und_immer_anzeigen(self):
        self.assertEqual(usage.collect([], []), {})
        used = [usage.Use("claude", str(modules.CLAUDE_HOME))]
        self.assertEqual(list(usage.collect(used, [])), ["claude"])
        self.assertTrue(usage.toggle_always("codex"))
        self.assertEqual(list(usage.collect(used, usage.read_always())), ["claude", "codex"])
        self.assertEqual(list(usage.collect([], usage.read_always())), ["codex"])
        self.assertFalse(usage.toggle_always("codex"))
        self.assertEqual(usage.collect([], usage.read_always()), {})

    def test_mehrere_claude_konten(self):
        env = {"CLAUDE_CONFIG_DIR": "/x/.claude-arbeit"}
        uses = [usage.classify("claude"), usage.classify("claude", environ=env)]
        self.assertEqual(sorted(row.label for row in usage.collect(uses, [])["claude"]), ["arbeit", "standard"])

    def test_agy_rest_wird_verbrauch(self):
        (name, counters), = usage.parse_agy(AGY)
        self.assertEqual(name, "Gemini")
        self.assertEqual(counters, [["5h", 0, ""], ["Woche", 93, "12-08 12:04Z"]])

    def test_opencode_nur_genutztes_modell(self):
        database = sqlite3.connect(usage.OPENCODE_DB)
        database.execute("create table session (model, directory, cost, tokens_input, tokens_output, time_updated)")
        now = int(time.time() * 1000)
        database.executemany("insert into session values (?,?,?,?,?,?)", [
            ('{"id":"a"}', "/p", 1.5, 10, 10, now), ('{"id":"b"}', "/q", 0, 4000, 1000, now)])
        database.commit()
        database.close()
        used = usage.collect([usage.Use("lokal", "opencode", "/p")], [])["lokal"]
        self.assertEqual([(row.label, row.values) for row in used], [("opencode · a", "$1.50 (7 T)")])
        alle = usage.collect([], ["lokal"])["lokal"]
        self.assertEqual(alle[1].values, "5k Token, keine Kosten gemeldet (7 T)")

    def test_darstellung_schmal_und_breit(self):
        blocks = usage.collect([usage.Use("claude", str(modules.CLAUDE_HOME)), usage.Use("cursor", "")], [])
        narrow = usage.render(blocks, 42, False)
        wide = usage.render(blocks, 100, False)
        self.assertNotIn("█", narrow)
        self.assertNotIn("Dec 5", narrow)
        self.assertIn("█", wide)
        self.assertIn("Dec 5", wide)
        self.assertTrue(all(len(line) <= 42 for line in narrow.splitlines()), narrow)
        self.assertIn("unbekannt", narrow)
        colored = usage.render(blocks, 42, True)
        self.assertIn("38;5;208mCLAUDE", colored)
        self.assertIn("\033[31m 91%", colored)
        self.assertEqual(re.sub(r"\033\[[0-9;]*m", "", colored), narrow)

    def test_cursor_bildschirm(self):
        screen = (" Usage • Team                      Resets 24. Dez.\n Category        Current   Usage\n"
                  " Included        12% used  ░░\n   Auto          0.6% used ░░\n   API           30% used  ░░\n"
                  " On-Demand       $0        ——\n")
        self.assertEqual(usage.parse_cursor(screen), [
            ["enthalten", [["gesamt", 12, "24. Dez."], ["intern/Auto", 1, ""], ["extern/API", 30, ""]]], ["nach Bedarf", "$0"]])
        self.assertEqual(usage.parse_cursor("Esc to close"), [])
        (self.home / "cursor.json").write_text(json.dumps({"t": time.time(), "rows": usage.parse_cursor(screen)}))
        self.assertIn("30%", usage.render(usage.collect([usage.Use("cursor", "")], []), 42, False))

    def test_helfer_bleibt_bis_session_zu(self):
        helper = usage.Use("agy", "", "/p")
        self.assertEqual(usage.remember({"%1:10": [helper]}, {"%1:10", "%2:20"}), [helper])
        self.assertEqual(usage.remember({}, {"%1:10", "%2:20"}), [helper])
        self.assertEqual(usage.remember({}, {"%2:20"}), [])

    def test_untere_leiste_claude_nur_bei_nutzung(self):
        self.assertEqual(usage.format_claude_limits(usage.collect_claude([usage.Use("agy", "")], [])), "")
        self.assertEqual(usage.format_claude_limits(usage.collect_claude([], ["claude"])), "5h 2% · Woche 91%")

    def test_kaestchen_oben_oder_unten(self):
        position, text = bov.border_options("3.4", "X")
        self.assertEqual(position, "bottom")
        self.assertNotIn("range=", text)
        for version in ("3.7", "3.8", "next-3.9", "4.0"):
            position, text = bov.border_options(version, "X")
            self.assertEqual(position, "top", version)
            self.assertIn("#[range=control|9]", text)

    def test_namenszeile_fest_oben(self):
        self.assertEqual(bov.border_options("3.4", "X", "top")[0], "top")
        self.assertEqual(bov.border_options("3.8", "X", "bottom")[0], "bottom")
        self.assertEqual(bov.border_options("3.4", "X", "auto")[0], "bottom")

    def test_helfer_aus_befehlen(self):
        def kinds(command):
            return [use.provider for use in usage.classify_command(command)]
        self.assertEqual(kinds("cd x && nohup ~/agy-home/bin/agy-job 'tu was' &"), ["agy"])
        self.assertEqual(kinds("FOO=1 timeout 60 codex exec 'a; b' | tail\nollama run llama3 hi"), ["codex", "lokal"])
        self.assertEqual(kinds("ls\n# it's\nagy -p x"), ["agy"])
        self.assertEqual(kinds("python3 - <<'EOF'\nx(\"codex\")\ncodex\nEOF\nagy -p x"), ["agy"])
        self.assertEqual(kinds("python3 -c '\ncodex\n'"), [])
        for harmlos in ("which agy", "grep -r 'x; agy' .", "agy usage --output-format json", "codex --version", "claude -p hallo", "echo 'offen"):
            self.assertEqual(kinds(harmlos), [], harmlos)

    def test_helfer_aus_verlauf_nur_neue(self):
        def line(stamp, command):
            return json.dumps({"timestamp": stamp, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}) + "\n"
        path = self.home / "t.jsonl"
        path.write_text(line("2020-01-01T00:00:00Z", "codex exec x") + line("2030-01-01T00:00:00Z", "agy -p x") + "{halb")
        uses, offset = usage.transcript_uses(path, 0, time.time() - 60)
        self.assertEqual([use.provider for use in uses], ["agy"])
        self.assertEqual(usage.transcript_uses(path, offset, 0), ([], offset))

    def test_namenlose_panes_zaehlen_nicht(self):
        with mock.patch.object(usage.subprocess, "run") as run:
            run.return_value.stdout = "\t%0:1\nhaupt\t%1:2\n"
            self.assertEqual(usage.pane_keys(), {"haupt": "%1:2"})

    def test_codex_limits(self):
        self.assertEqual(usage.codex_rows()[0].values, "noch keine Daten von Codex")
        folder = self.home / "codex/sessions/2026/12/04"
        folder.mkdir(parents=True)
        (folder / "rollout-a.jsonl").write_text(json.dumps({"payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": 12.4, "window_minutes": 300}, "secondary": {"used_percent": 70, "window_minutes": 10080}}}}) + "\n")
        self.assertEqual([(c.label, c.percent) for c in usage.codex_rows()[0].values], [("5h", 12), ("Woche", 70)])

    def test_kontextfenster(self):
        self.assertEqual(modules.context_window("claude-sonnet-5-5", 50_000), 1_000_000)
        self.assertEqual(modules.context_window("claude-sonnet-4-5", 50_000), 200_000)


class Unteragenten(Basis):
    def agent(self, name, meta, age=0, lines=()):
        folder = self.home / "projects/p/s1/subagents"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"agent-{name}.meta.json").write_text(json.dumps(meta))
        transcript = folder / f"agent-{name}.jsonl"
        transcript.write_text("\n".join(lines))
        os.utime(transcript, (time.time() - age,) * 2)

    def test_nur_aktive_und_kaestchen_verschwindet(self):
        with mock.patch.object(modules, "claude_homes", return_value=[self.home]):
            self.agent("a", {"description": "läuft\x1b[2J"}, lines=[json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/x\x1b]0;boese\x07"}}]}}), "kaputt"])
            self.agent("b", {"finished": True})
            self.agent("c", {}, age=subagents.STALE_SECONDS + 5)
            found = subagents.active_subagents("s1")
            self.assertEqual(len(found), 1)
            popup = subagents.render_popup(found, 0, False, 80, 20) + subagents.render_popup(found, 0, True, 80, 20)
            self.assertIn("→ Read /x", popup)
            self.assertNotIn("\x1b", popup)
            self.agent("a", {"finished": True})
            self.assertEqual(subagents.badge_text(len(subagents.active_subagents("s1"))), "")
        self.assertEqual(subagents.badge_text(2), "+2 Unteragenten")
        self.assertEqual(subagents.badge_text(1), "+1 Unteragent")


if __name__ == "__main__":
    unittest.main()
