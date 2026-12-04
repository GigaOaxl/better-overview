"""Tests gegen echten tmux auf eigenem Socket (BOV_SOCK), räumt selbst auf."""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BOV = Path(__file__).resolve().parent.parent / "bov.py"
SOCK = f"bovtest{os.getpid()}"
ENV = {**os.environ, "BOV_SOCK": SOCK}
CFG = '''theme = "{theme}"
[[verbund]]
name = "A"
[[verbund.session]]
name = "a1"
cmd = "sleep 600"
[[verbund.session]]
name = "a2"
cmd = "sleep 600"
[[verbund]]
name = "B"
[[verbund.session]]
name = "b1"
cmd = "sleep 600"
'''

def bov(*a, ok=True):
    r = subprocess.run([sys.executable, str(BOV), *a], env=ENV, capture_output=True, text=True)
    if ok:
        assert r.returncode == 0, r.stderr
    return r

def tmux(*a):
    return subprocess.run(["tmux", "-L", SOCK, *a], capture_output=True, text=True).stdout.strip().splitlines()

def in_pane(name, home, *a):
    """bov-Aufruf in der echten Shell des Panes (Umgebung und Prozessbaum wie bei einer echten Session)."""
    pid = next(l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" " + name))
    d = tempfile.mkdtemp()
    (Path(d) / "args").write_bytes(b"\0".join(x.encode() for x in a))  # Argumente per Datei: Steuerzeichen/Zeilenumbrüche überleben send-keys nicht
    tmux("send-keys", "-t", pid, f"xargs -0 -a {d}/args env BOV_HOME={home} BOV_SOCK={SOCK} python3 {BOV} >{d}/o 2>{d}/e; echo $? >{d}/rc", "Enter")
    for _ in range(100):
        if (Path(d) / "rc").exists() and (Path(d) / "rc").read_text().strip():
            break
        time.sleep(0.1)
    rc = int((Path(d) / "rc").read_text() or 99)
    rc = 1 if rc == 123 else rc  # xargs meldet "Kind endete mit 1..125" als 123
    return subprocess.CompletedProcess(a, rc, (Path(d) / "o").read_text(), (Path(d) / "e").read_text())

class Basis(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = self.write("ascii")

    def tearDown(self):
        subprocess.run(["tmux", "-L", SOCK, "kill-server"], capture_output=True)
        shutil.rmtree(self.dir)

    def write(self, theme, name="bov.toml"):
        p = Path(self.dir) / name
        p.write_text(CFG.format(theme=theme))
        return str(p)

    def start(self):
        bov("start", self.cfg, "--detach")


@unittest.skipUnless(shutil.which("tmux"), "tmux fehlt")
class BovTest(Basis):

    def test_layout(self):  # Fenster pro Verbund, Pane pro Session, Titel = Name
        self.start()
        self.assertEqual(tmux("list-windows", "-F", "#{window_name}"), ["A", "B"])
        self.assertEqual(sorted(tmux("list-panes", "-a", "-F", "#{@bov_name}")), ["a1", "a2", "b1"])

    def test_add_drop_trifft_nur_gewaehltes_pane(self):
        self.start()
        bov("add", "A", "neu", "sleep 600")
        self.assertEqual(len(tmux("list-panes", "-a")), 4)
        bov("drop", "neu")
        self.assertEqual(sorted(tmux("list-panes", "-a", "-F", "#{@bov_name}")), ["a1", "a2", "b1"])

    def test_drop_unbekannt_ist_harmlos(self):
        self.start()
        self.assertEqual(bov("drop", "gibts-nicht").returncode, 0)
        self.assertEqual(len(tmux("list-panes", "-a")), 3)

    def test_theme_wird_gesetzt(self):
        bov("start", self.write("norton", "n.toml"), "--detach")
        self.assertEqual(tmux("show-options", "-gv", "pane-border-lines"), ["double"])

    def test_titel_bleibt_trotz_programm(self):  # KI-CLIs setzen den Terminaltitel; unser Name darf dabei nicht verloren gehen
        self.start()
        pid = tmux("list-panes", "-a", "-F", "#{pane_id}")[0]
        tmux("select-pane", "-t", pid, "-T", "fremd")  # wirkt wie der Titel-Befehl eines Programms
        self.assertEqual(tmux("display-message", "-p", "-t", pid, "#{pane_title}"), ["fremd"])
        self.assertEqual(tmux("display-message", "-p", "-t", pid, "#{@bov_name}"), ["a1"])

    def test_fehler_statt_stacktrace(self):
        for args, text in [(["start", "/gibt/es/nicht.toml"], "nicht lesbar"),
                           (["start", self.write("nix", "x.toml")], "unbekanntes Theme"),
                           (["add", "A", "x", "sleep 1"], "kein bov-Server")]:
            r = bov(*args, ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(text, r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_doppelstart_und_stop(self):
        self.start()
        self.assertIn("läuft bereits", bov("start", self.cfg, "--detach", ok=False).stderr)
        bov("stop")
        self.assertEqual(tmux("list-sessions"), [])

    def test_zeitgrenze(self):  # großzügig: nur "nicht spürbar langsam", kein Mikro-Benchmark
        self.start()
        t = time.time(); bov("add", "A", "z", "sleep 600"); add = time.time() - t
        t = time.time(); bov("drop", "z"); drop = time.time() - t
        self.assertLess(add, 1.0); self.assertLess(drop, 1.0)

    def geo(self, win):
        return [l.split() for l in tmux("list-panes", "-t", f"{SOCK}:{win}", "-F", "#{@bov_name} #{pane_width} #{pane_height} #{pane_left} #{pane_top}")]

    def test_grid_quad_und_fehlende_slots(self):
        bov("start", str(self.cfg), "--detach")
        bov("layout", "A", "quad")  # 2 Panes: linke Spalte hat 2 Slots, rechte entfällt -> übereinander
        g = self.geo("A")
        self.assertEqual({p[1] for p in g}, {"200"}) if len(g) == 1 else self.assertEqual(len({p[3] for p in g}), 1)
        bov("add", "A", "a3", "sleep 600"); bov("add", "A", "a4", "sleep 600")
        bov("layout", "A", "quad")
        g = self.geo("A")
        self.assertEqual(len(g), 4)
        self.assertEqual(len({p[3] for p in g}), 2)  # zwei Spalten
        self.assertEqual(len({p[4] for p in g}), 2)  # zwei Zeilen

    def test_grid_ueberzaehlig_im_letzten_stapel(self):
        import grids
        self.assertEqual(grids.plan("half", 5)[0], [1, 4])
        self.assertEqual(grids.plan("nine", 2)[0], [2])
        self.assertEqual(grids.plan("quad", 1)[0], [1])

    def test_grid_unbekannt_meldet_fehler(self):
        bov("start", str(self.cfg), "--detach")
        r = bov("layout", "A", "nope", ok=False)
        self.assertNotEqual(r.returncode, 0); self.assertIn("unbekanntes Grid", r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_move_und_swap(self):
        bov("start", str(self.cfg), "--detach")
        bov("move", "a2", "B")
        self.assertEqual(sorted(p[0] for p in self.geo("B")), ["a2", "b1"])
        bov("move", "a1", "Neu")  # Verbund wird angelegt
        self.assertIn("Neu", tmux("list-windows", "-F", "#{window_name}"))
        bov("swap", "a2", "b1")
        self.assertEqual(sorted(p[0] for p in self.geo("B")), ["a2", "b1"])
        self.assertNotEqual(bov("move", "gibtsnicht", "B", ok=False).returncode, 0)

    def test_relayout_nach_resize(self):
        bov("start", str(self.cfg), "--detach")
        bov("layout", "B", "half"); bov("add", "B", "b2", "sleep 600")
        tmux("resize-window", "-t", f"{SOCK}:B", "-x", "120", "-y", "30")
        bov("relayout")
        self.assertEqual(sum(int(p[1]) for p in self.geo("B")) + 1, 120)

    def test_zehn_sessions_in_grid(self):
        cfg = Path(self.dir) / "ten.toml"
        cfg.write_text('[[verbund]]\nname = "X"\nlayout = "sixer"\n' + ''.join(f'[[verbund.session]]\nname = "s{i}"\ncmd = "sleep 600"\n' for i in range(10)))
        bov("start", str(cfg), "--detach")
        self.assertEqual(len(self.geo("X")), 10)

    def test_grids_summe_passt(self):  # Rechenprobe: Spalten + Rahmen ergeben genau die Breite
        import grids
        for name in grids.GRIDS:
            for n in range(1, 12):
                lay = grids.layout(name, n, 173, 47)
                self.assertTrue(lay.split(",")[1].startswith("173x47"))

    def fake_home(self):
        h = Path(self.dir) / "home"; (h / ".claude/projects/p").mkdir(parents=True); (h / ".claude/sessions").mkdir()
        (h / ".claude/sessions/1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s1", "name": "alpha", "status": "busy"}))
        out = {"type": "assistant", "sessionId": "s1", "timestamp": "2026-11-30T10:00:00.000Z",
               "message": {"content": [{"type": "tool_use", "name": "SendMessage", "input": {"to": "beta", "message": "Hallo beta"}}]}}
        inc = {"type": "queue-operation", "operation": "enqueue", "sessionId": "s2", "timestamp": "2026-11-30T10:00:01.000Z",
               "content": '<cross-session-message from="uds:x" from-name="alpha">\nHallo beta\n</cross-session-message>'}
        kaputt = {"type": "assistant", "sessionId": "s1", "message": {"content": [{"type": "tool_use", "name": "SendMessage", "input": {}}]}}
        (h / ".claude/projects/p/a.jsonl").write_text("\n".join([json.dumps(out), json.dumps(inc), json.dumps(kaputt), "kein json SendMessage"]) + "\n")
        return {**os.environ, "HOME": str(h)}

    def test_chat_modul_dedupliziert_und_ueberlebt_muell(self):
        r = subprocess.run([sys.executable, str(BOV.parent / "modules.py"), "chat", "--once"], env=self.fake_home(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("Hallo beta"), 1)  # Sender- und Empfängersicht = eine Zeile
        self.assertIn("alpha -> beta", r.stdout)

    def test_chat_modul_leer(self):
        env = self.fake_home(); (Path(env["HOME"]) / ".claude/projects/p/a.jsonl").unlink()
        r = subprocess.run([sys.executable, str(BOV.parent / "modules.py"), "chat", "--once"], env=env, capture_output=True, text=True)
        self.assertIn("noch keine Nachrichten", r.stdout)

    def test_status_modul(self):
        r = subprocess.run([sys.executable, str(BOV.parent / "modules.py"), "status", "--once"], env=self.fake_home(), capture_output=True, text=True)
        self.assertIn("alpha", r.stdout); self.assertIn("busy", r.stdout)

    def test_type_in_config_startet_modul_und_unbekannter_typ_meldet_fehler(self):
        cfg = Path(self.dir) / "m.toml"
        cfg.write_text('[[verbund]]\nname = "M"\n[[verbund.session]]\nname = "chat"\ntype = "chat"\n')
        bov("start", str(cfg), "--detach")
        self.assertIn("modules.py chat", tmux("list-panes", "-t", f"{SOCK}:M", "-F", "#{pane_start_command}")[0])
        bov("stop")
        cfg.write_text('[[verbund]]\nname = "M"\n[[verbund.session]]\nname = "x"\ntype = "quatsch"\n')
        r = bov("start", str(cfg), "--detach", ok=False)
        self.assertIn("unbekannter Modul-Typ", r.stderr); self.assertNotIn("Traceback", r.stderr)

    # --- Haupt-Session ---
    def lead_setup(self, extra=""):
        cfg = Path(self.dir) / "lead.toml"
        cfg.write_text(f'''[control]
lead = "boss"
{extra}
[[verbund]]
name = "L"
[[verbund.session]]
name = "boss"
cmd = "bash --norc"
[[verbund.session]]
name = "worker"
cmd = "bash --norc"
[[verbund.session]]
name = "asker"
cmd = "sh -c 'echo \\"Do you want to proceed? (y/n)\\"; cat'"
[[verbund.session]]
name = "other"
cmd = "cat"
''')
        bov("start", str(cfg), "--detach")
        time.sleep(0.4)
        self.home = Path(self.dir) / "bovhome"
        sock = tmux("display-message", "-p", "#{socket_path}")[0]
        pane = lambda n: [l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" " + n)][0]
        self.as_boss = {**ENV, "BOV_HOME": str(self.home), "PANE_NAME": "boss"}  # läuft wirklich im Pane (Prozessbaum zählt, nicht die Umgebung)
        self.as_worker = {**self.as_boss, "PANE_NAME": "worker"}
        self.outside = {**ENV, "BOV_HOME": str(self.home)}

    def run_bov(self, env, *a):
        if "PANE_NAME" not in env:
            return subprocess.run([sys.executable, str(BOV), *a], env=env, capture_output=True, text=True)
        return in_pane(env["PANE_NAME"], env.get("BOV_HOME", ""), *a)

    def test_lead_sendet_mit_markierung_und_liest(self):
        self.lead_setup()
        r = self.run_bov(self.as_boss, "send", "worker", "bitte Tests laufen lassen")
        self.assertEqual(r.returncode, 0, r.stderr)
        time.sleep(0.4)
        out = self.run_bov(self.as_boss, "read", "worker", "20").stdout
        self.assertIn("[bov lead boss] bitte Tests laufen lassen", out)
        log = (self.home / "control.log").read_text()
        self.assertIn("'send'\t'boss'\t'worker'\t'ok'", log); self.assertIn("'read'\t'boss'\t'worker'\t'ok'", log)

    def test_nur_lead_darf(self):
        self.lead_setup()
        for env in (self.as_worker, self.outside):
            for cmd in (("send", "other", "hallo"), ("read", "other")):
                r = self.run_bov(env, *cmd)
                self.assertNotEqual(r.returncode, 0); self.assertIn("nur die Haupt-Session", r.stderr)
        self.assertEqual(self.run_bov(self.as_boss, "read", "other").returncode, 0)
        self.assertEqual(sum("abgelehnt" in l for l in (self.home / "control.log").read_text().splitlines()), 4)

    def test_fremder_tmux_socket_zaehlt_nicht(self):  # gleiche Pane-ID in anderem tmux darf nichts bewirken
        self.lead_setup()
        env = {k: v for k, v in self.as_boss.items() if k != "PANE_NAME"} | {"TMUX": "/tmp/tmux-1/anderer,1,0", "TMUX_PANE": "%1"}
        self.assertIn("nur die Haupt-Session", self.run_bov(env, "send", "worker", "x1").stderr)

    def test_bestaetigung_steuerzeichen_und_prompt_abgelehnt(self):
        self.lead_setup()
        for txt in ("y", "yes", "1", "Enter", "zwei\nzeilen", "esc\x1b[A"):
            r = self.run_bov(self.as_boss, "send", "worker", txt)
            self.assertNotEqual(r.returncode, 0, txt)
        r = self.run_bov(self.as_boss, "send", "asker", "mach weiter")
        self.assertIn("Berechtigungsabfrage", r.stderr)
        self.assertNotIn("mach weiter", self.run_bov(self.as_boss, "read", "asker").stdout)

    def test_targets_beschraenkt_und_selbst_und_unbekannt(self):
        self.lead_setup('targets = ["worker"]')
        self.assertEqual(self.run_bov(self.as_boss, "send", "worker", "ok gehts").returncode, 0)
        self.assertIn("nicht in [control] targets", self.run_bov(self.as_boss, "send", "other", "hallo").stderr)
        self.assertIn("selbst", self.run_bov(self.as_boss, "send", "boss", "hallo").stderr)
        self.assertNotEqual(self.run_bov(self.as_boss, "send", "gibtsnicht", "hallo").returncode, 0)

    def test_ohne_control_abschnitt_alles_zu(self):
        bov("start", str(self.cfg), "--detach")
        self.assertIn("keine Haupt-Session", self.run_bov({**ENV, "BOV_HOME": self.dir}, "send", "a2", "hallo").stderr)

    def test_control_config_validiert(self):
        cfg = Path(self.dir) / "bad.toml"
        cfg.write_text('[control]\nlead = "nix"\n[[verbund]]\nname = "A"\n[[verbund.session]]\nname = "a"\n')
        r = bov("start", str(cfg), "--detach", ok=False)
        self.assertIn("[control]", r.stderr); self.assertNotIn("Traceback", r.stderr)

    def test_check_text_rein(self):
        import control
        self.assertIsNone(control.check_text("bitte Ticket 5 prüfen"))
        self.assertTrue(control.looks_like_prompt("foo\nDo you want to proceed?\n❯ 1. Yes"))
        self.assertFalse(control.looks_like_prompt("alles normal\n$ "))

    def test_status_ohne_crash(self):
        self.assertTrue(bov("status").stdout.strip())

if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(shutil.which("tmux"), "tmux fehlt")
class Durchtest(Basis):
    """Regressionen aus dem Ende-zu-Ende-Durchtest."""
    def err(self, *a):
        r = bov(*a, ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        return r.stderr

    def test_ohne_server_freundlich(self):
        for a in (("add", "A", "x", "bash"), ("drop", "x"), ("layout", "A", "quad"), ("lead", "x"), ("stop",)):
            self.assertIn("kein bov-Server", self.err(*a))

    def test_doppelte_namen_und_unbekannter_verbund(self):
        self.start()
        self.assertIn("gibt es schon", self.err("add", "A", "a1", "bash"))
        self.assertIn("nicht gefunden", self.err("layout", "Nix", "quad"))
        self.assertIn("unbekannt", self.err("theme", "quatsch"))
        bad = Path(self.dir) / "d.toml"
        bad.write_text(CFG.format(theme="ascii") + '[[verbund.session]]\nname = "a1"\n')
        bov("stop")
        self.assertIn("doppelt", self.err("start", str(bad), "--detach"))
        self.assertEqual(tmux("list-sessions"), [])  # kein halber Server

    def test_add_legt_verbund_an_und_drop_letzte_beendet_server(self):
        self.start()
        bov("add", "Neu", "n1", "sleep 600")
        self.assertIn("Neu", tmux("list-windows", "-F", "#{window_name}"))
        for n in ("a1", "a2", "b1", "n1"):
            bov("drop", n)
        self.assertEqual(tmux("list-sessions"), [])

    def test_drop_unbekannt_ok_und_theme_zur_laufzeit(self):
        self.start()
        self.assertEqual(bov("drop", "gibts-nicht").returncode, 0)
        bov("theme", "norton")
        self.assertIn("norton", bov("theme").stdout)

    def test_pane_ende_relayout(self):  # Session beendet sich selbst -> Rest füllt das Fenster
        self.start()
        bov("add", "A", "kurz", "sleep 1")
        time.sleep(3)
        self.assertEqual(sorted(tmux("list-panes", "-t", f"{SOCK}:=A", "-F", "#{@bov_name}")), ["a1", "a2"])
        h = sum(int(x) for x in tmux("list-panes", "-t", f"{SOCK}:=A", "-F", "#{pane_height}"))
        self.assertGreaterEqual(h, 46)  # 50 Zeilen minus Statuszeile/Rahmen, nichts verwaist

    def test_boss_lebenszyklus(self):
        self.start()
        bov("add", "A", "boss", "bash --norc")
        def als(name, *a):
            return in_pane(name, "", *a)
        self.assertEqual(als("boss", "send", "a1", "hi").returncode, 1)  # kein lead
        bov("lead", "boss", "a1")
        self.assertEqual(als("boss", "send", "a1", "hi").returncode, 0)
        self.assertEqual(als("boss", "send", "a2", "hi").returncode, 1)  # nicht in targets
        bov("add", "A", "w", "bash --norc")
        self.assertEqual(als("w", "send", "a2", "hi").returncode, 1)     # kein lead
        self.assertEqual(als("boss", "lead", "boss").returncode, 1)      # Selbstermächtigung verboten
        bov("drop", "boss")
        bov("add", "A", "boss", "bash --norc")  # gleicher Name, neues Pane: erbt nichts
        self.assertEqual(als("boss", "send", "a1", "hi").returncode, 1)
        bov("lead", "boss", "a1")
        self.assertEqual(als("boss", "send", "a1", "hi").returncode, 0)
        bov("lead", "--off")
        self.assertEqual(als("boss", "send", "a1", "hi").returncode, 1)

    def test_menue_aktionen(self):  # was das F1-Menü ausführt: act add / layout <grid> / drop <pane-id>
        self.start()
        bov("act", "add", "m1", "sleep 600")
        self.assertIn("m1", tmux("list-panes", "-a", "-F", "#{@bov_name}"))
        pid = next(l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" m1"))
        bov("act", "drop", pid)
        self.assertNotIn("m1", tmux("list-panes", "-a", "-F", "#{@bov_name}"))
        bov("act", "layout", "quad")
        self.assertEqual(bov("act", "layout", "gibtsnicht").returncode, 0)  # Fehler wird Meldung, kein Absturz

    def test_falscher_befehl_bleibt_sichtbar(self):  # Feld schließt nicht stumm, sondern zeigt den Grund
        self.start()
        bov("add", "A", "kaputt", "gibtsnicht --x")
        time.sleep(1.5)
        pid = next(l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" kaputt"))
        self.assertIn("konnte nicht starten", "\n".join(tmux("capture-pane", "-p", "-t", pid)))


class Fehlerjagd(Basis):
    """Regressionstests aus der Fehlerjagd (UI, UX, Workflow, Funktion)."""
    def test_config_falsche_typen_freundlich(self):
        for body in ("verbund = [1]", 'theme = [1]\n[[verbund]]\nname="a"\n[[verbund.session]]\nname="x"',
                     'control = "x"\n[[verbund]]\nname="a"\n[[verbund.session]]\nname="x"',
                     '[[verbund]]\nname="a.b"\n[[verbund.session]]\nname="x"',
                     '[[verbund]]\nname="a"\n[[verbund.session]]\nname=5'):
            p = Path(self.dir) / "t.toml"; p.write_text(body)
            r = bov("start", str(p), "--detach", ok=False)
            self.assertEqual(r.returncode, 1, body); self.assertNotIn("Traceback", r.stderr, body)

    def test_reihenfolge_und_namen(self):
        p = Path(self.dir) / "q.toml"
        p.write_text('[[verbund]]\nname="Q"\nlayout="quad"\n' + "".join(f'[[verbund.session]]\nname="{n}"\ncmd="sleep 99"\n' for n in "ABCD"))
        bov("start", str(p), "--detach")
        self.assertEqual(tmux("list-panes", "-t", f"{SOCK}:=Q", "-F", "#{@bov_name}"), list("ABCD"))
        for args in (("Q", "", "sleep 9"), ("Q", "%1", "sleep 9"), ("V.1", "n", "sleep 9")):
            self.assertEqual(bov("add", *args, ok=False).returncode, 1)
        self.assertEqual(len(tmux("list-panes", "-a")), 4)  # nichts halb angelegt

    def test_parallele_add(self):
        self.start()
        ps = [subprocess.Popen([sys.executable, str(BOV), "add", "N", f"p{i}", "sleep 99"], env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(5)]
        [p.wait() for p in ps]
        self.assertEqual(tmux("list-windows", "-F", "#{window_name}").count("N"), 1)

    def test_grab_eingaben_und_kaputte_dateien(self):
        home = Path(self.dir) / "h"; (home / ".claude/sessions").mkdir(parents=True)
        sl = subprocess.Popen(["sleep", "60"])
        try:
            (home / ".claude/sessions/1.json").write_text(json.dumps({"pid": sl.pid, "sessionId": "s1", "cwd": "/tmp", "name": "Eins", "status": "idle"}))
            (home / ".claude/sessions/2.json").write_text("[]")
            env = {**ENV, "HOME": str(home)}
            for eingabe in ("0\n", "99\n", "abc\n", "1,x\n", "\n", ""):
                r = subprocess.run([sys.executable, str(BOV), "grab"], env=env, input=eingabe, capture_output=True, text=True)
                self.assertNotIn("Traceback", r.stderr, eingabe); self.assertEqual(sl.poll(), None)
            self.assertIn("Eins", subprocess.run([sys.executable, str(BOV), "status"], env=env, capture_output=True, text=True).stdout)
        finally:
            sl.kill(); sl.wait()

    def test_schutz_text_und_log(self):
        import control
        for t in ("j", "ja", "y.", "yes please", "1)", "y​", "ｙ", "a\x7fb", "a\u009bb", "x" * 3000):
            self.assertIsNotNone(control.check_text(t), repr(t))
        self.assertIsNone(control.check_text("bitte Tests laufen lassen"))
        os.environ["BOV_HOME"] = self.dir
        try:
            control.log("read", "?", "zz\n2099\tsend", "x", "abgelehnt")
        finally:
            del os.environ["BOV_HOME"]
        self.assertEqual(len((Path(self.dir) / "control.log").read_text().splitlines()), 1)

    def test_chat_kaputte_zeit_und_escape(self):
        import modules
        zeile = lambda ts: json.dumps({"timestamp": ts, "type": "queue-operation", "operation": "enqueue", "sessionId": "x",
                                       "content": '<cross-session-message from-name="a">hi \x1b[2J</cross-session-message>'})
        for ts in ("garbage", 12345, "9999-12-31T23:59:59Z"):
            self.assertIsNone(modules.parse(zeile(ts), {}), ts)
        self.assertNotIn("\x1b", modules.parse(zeile("2026-11-30T10:00:00Z"), {})[3])

    @unittest.skipUnless(shutil.which("reptyr") and "cap_sys_ptrace" in subprocess.run(["getcap", "/usr/bin/reptyr"], capture_output=True, text=True).stdout, "reptyr mit Freigabe nötig")
    def test_grab_umzug_ohne_beenden(self):
        home = Path(self.dir) / "h"; (home / ".claude/sessions").mkdir(parents=True)
        subprocess.run(["tmux", "-L", SOCK + "alt", "new-session", "-d", "-x", "80", "-y", "20",
                        "python3 -u -c \"import sys\nfor n,l in enumerate(sys.stdin,1): print('echo',n,l.strip(),flush=True)\""])
        try:
            time.sleep(1)
            pp = subprocess.run(["tmux", "-L", SOCK + "alt", "list-panes", "-F", "#{pane_pid}"], capture_output=True, text=True).stdout.split()[0]
            kids = subprocess.run(["pgrep", "-P", pp], capture_output=True, text=True).stdout.split()
            pid = int(kids[0] if kids else pp)
            (home / ".claude/sessions/1.json").write_text(json.dumps({"pid": pid, "sessionId": "s1", "cwd": "/tmp", "name": "Umzug", "status": "busy"}))
            subprocess.run([sys.executable, str(BOV), "grab"], env={**ENV, "HOME": str(home)}, input="1\nj\n", capture_output=True, text=True)
            time.sleep(3)
            p = [l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" Umzug")][0]
            tmux("send-keys", "-t", p, "hallo", "Enter"); time.sleep(1)
            self.assertIn("echo 1 hallo", "\n".join(tmux("capture-pane", "-p", "-t", p)))
            self.assertTrue(Path(f"/proc/{pid}").exists())  # nicht beendet, nur umgezogen
        finally:
            subprocess.run(["tmux", "-L", SOCK + "alt", "kill-server"], capture_output=True)

    @unittest.skipUnless(shutil.which("reptyr") and shutil.which("gdb") and "cap_sys_ptrace" in subprocess.run(["getcap", "/usr/bin/gdb"], capture_output=True, text=True).stdout, "reptyr+gdb mit Freigabe nötig")
    def test_umzug_spiegelt_ins_alte_terminal(self):
        """Altes Terminal (mit Shell) zeigt nach dem Umzug das bov-Feld; Eingabe von dort kommt an."""
        home = Path(self.dir) / "h2"; (home / ".claude/sessions").mkdir(parents=True)
        old = SOCK + "alt2"
        subprocess.run(["tmux", "-L", old, "new-session", "-d", "-x", "90", "-y", "20", "bash --norc -i"])
        try:
            time.sleep(1)
            subprocess.run(["tmux", "-L", old, "send-keys", "python3 -u -c \"import sys\nfor n,l in enumerate(sys.stdin,1): print('echo',n,l.strip(),flush=True)\"", "Enter"])
            time.sleep(1.5)
            pp = subprocess.run(["tmux", "-L", old, "list-panes", "-F", "#{pane_pid}"], capture_output=True, text=True).stdout.split()[0]
            pid = int(subprocess.run(["pgrep", "-P", pp], capture_output=True, text=True).stdout.split()[0])
            (home / ".claude/sessions/1.json").write_text(json.dumps({"pid": pid, "sessionId": "s2", "cwd": "/tmp", "name": "Spiegel", "status": "idle"}))
            subprocess.run([sys.executable, str(BOV), "grab"], env={**ENV, "HOME": str(home)}, input="1\nj\n", capture_output=True, text=True)
            time.sleep(6)
            subprocess.run(["tmux", "-L", old, "send-keys", "vonalt", "Enter"]); time.sleep(1.5)
            p = [l.split()[0] for l in tmux("list-panes", "-a", "-F", "#{pane_id} #{@bov_name}") if l.endswith(" Spiegel")][0]
            self.assertIn("echo 1 vonalt", "\n".join(tmux("capture-pane", "-p", "-t", p)))  # Eingabe im alten Terminal erreicht den Prozess
            self.assertIn("echo 1 vonalt", subprocess.run(["tmux", "-L", old, "capture-pane", "-p"], capture_output=True, text=True).stdout)  # und ist dort sichtbar
        finally:
            subprocess.run(["tmux", "-L", old, "kill-server"], capture_output=True)


@unittest.skipUnless(shutil.which("tmux"), "tmux fehlt")
class ResizeUndStatus(Basis):
    """Manuelle Pane-Größen überleben Resize/F11; Status-Pane passt sich dynamisch an."""

    def _home(self, sessions):
        h = Path(self.dir) / "shome"
        (h / ".claude/sessions").mkdir(parents=True, exist_ok=True)
        (h / ".bov").mkdir(parents=True, exist_ok=True)
        (h / ".bov/limits.json").write_text(json.dumps({"t": time.time(), "session": [12, ""], "week": [34, ""]}))
        for f in (h / ".claude/sessions").glob("*.json"):
            f.unlink()
        for i, name in enumerate(sessions, 1):
            (h / f".claude/sessions/{i}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": f"s{i}", "name": name, "status": "idle"}))
        return h

    def _pane_geo(self, win):
        out = {}
        for l in tmux("list-panes", "-t", f"{SOCK}:={win}", "-F", "#{@bov_name} #{pane_id} #{pane_width} #{pane_height}"):
            n, pid, w, h = l.split()
            out[n] = (pid, int(w), int(h))
        return out

    def test_manuelles_verschieben_bleibt_bei_resize_und_resettet_bei_add_drop(self):
        self.start()
        bov("layout", "A", "half")
        # Zoom hin & zurück darf nicht fälschlich als manuell gelten
        p1 = self._pane_geo("A")["a1"][0]
        tmux("resize-pane", "-t", p1, "-Z")
        tmux("resize-pane", "-t", p1, "-Z")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=A", "@bov_custom"), ["0"])
        # Manuell verschieben: a1 auf 140 Spalten ziehen
        tmux("resize-pane", "-t", p1, "-x", "140")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=A", "@bov_custom"), ["1"])
        # F11 simulieren: größer, dann relayout --changed -> Proportionen bleiben (nicht 50/50 = 120)
        tmux("resize-window", "-t", f"{SOCK}:=A", "-x", "240", "-y", "60")
        bov("relayout", "--changed")
        self.assertGreater(self._pane_geo("A")["a1"][1], 150)
        # F11 zurück auf 200x49 -> wieder ~140
        tmux("resize-window", "-t", f"{SOCK}:=A", "-x", "200", "-y", "49")
        bov("relayout", "--changed")
        self.assertEqual(self._pane_geo("A")["a1"][1], 140)
        # Drop in anderem Verbund B darf manuelle Größen in A nicht zerstören
        bov("add", "B", "b2", "sleep 600")
        bov("drop", "b2")
        self.assertEqual(self._pane_geo("A")["a1"][1], 140)
        # Neue Session in A -> Standard-Grid greift wieder, @bov_custom zurückgesetzt
        bov("add", "A", "a3", "sleep 600")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=A", "@bov_custom"), ["0"])
        self.assertEqual(self._pane_geo("A")["a1"][1], 100)
        # Nochmal manuell ziehen, dann Drop in A -> wieder Reset aufs Standard-Grid
        tmux("resize-pane", "-t", p1, "-x", "140")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=A", "@bov_custom"), ["1"])
        bov("drop", "a3")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=A", "@bov_custom"), ["0"])
        self.assertEqual(self._pane_geo("A")["a1"][1], 100)

    def test_status_pane_hoehe_im_stapel_und_live_wachstum(self):
        h = self._home(["s1", "s2"])
        env = {**ENV, "HOME": str(h)}
        cfg = Path(self.dir) / "st.toml"
        cfg.write_text('''[[verbund]]
name = "S"
layout = "main-left"
[[verbund.session]]
name = "c1"
cmd = "sleep 600"
[[verbund.session]]
name = "c2"
cmd = "sleep 600"
[[verbund.session]]
name = "Status"
type = "status"
''')
        r = subprocess.run([sys.executable, str(BOV), "start", str(cfg), "--detach"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 2 Sessions, kein Verbraucher -> 2 Kopfzeilen + 2 + 1 = 5; @bov_custom bleibt 0
        g = self._pane_geo("S")
        self.assertEqual(g["Status"][2], 5)
        self.assertGreater(g["c2"][2], 30)  # Nachbar darüber erbt den freien Platz
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=S", "@bov_custom"), ["0"])
        # Live-Wachstum: 6 Sessions -> Höhe wächst automatisch auf 2 + 6 + 1 = 9
        self._home([f"s{i}" for i in range(1, 7)])
        for _ in range(25):
            if self._pane_geo("S")["Status"][2] == 9:
                break
            time.sleep(0.2)
        self.assertEqual(self._pane_geo("S")["Status"][2], 9)
        # Obergrenze: 25 Sessions -> gedeckelt auf max 40% der Fensterhöhe (49 * 0.4 = 19)
        self._home([f"s{i}" for i in range(1, 26)])
        for _ in range(25):
            if self._pane_geo("S")["Status"][2] >= 18:
                break
            time.sleep(0.2)
        self.assertEqual(self._pane_geo("S")["Status"][2], 19)
        # Manuell verschieben -> Live-Auto-Resize kämpft nicht gegen den Nutzer
        spid = self._pane_geo("S")["Status"][0]
        tmux("resize-pane", "-t", spid, "-y", "12")
        self.assertEqual(tmux("show-options", "-wqv", "-t", f"{SOCK}:=S", "@bov_custom"), ["1"])
        self._home(["nur-eins"])
        time.sleep(2.5)
        self.assertEqual(self._pane_geo("S")["Status"][2], 12)

    def test_status_pane_breite_in_einzelspalte_ohne_umbruch(self):
        h = self._home(["alpha"])
        env = {**ENV, "HOME": str(h)}
        cfg = Path(self.dir) / "stw.toml"
        cfg.write_text('''[[verbund]]
name = "W"
layout = "half"
[[verbund.session]]
name = "c1"
cmd = "sleep 600"
[[verbund.session]]
name = "Status"
type = "status"
''')
        r = subprocess.run([sys.executable, str(BOV), "start", str(cfg), "--detach"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        # Kurzer Name -> schrumpft auf 42 Spalten
        g = self._pane_geo("W")
        self.assertEqual(g["Status"][1], 42)
        self.assertGreater(g["c1"][1], 150)
        # Langer Name (55 Zeichen) -> wächst automatisch mit, damit nichts umbricht (ohne Grid-Hälfte zu überschreiten)
        long_name = "sehr-langer-session-name-" + "x" * 30
        self._home([long_name])
        for _ in range(25):
            if self._pane_geo("W")["Status"][1] > 60:
                break
            time.sleep(0.2)
        w_after = self._pane_geo("W")["Status"][1]
        self.assertGreaterEqual(w_after, 14 + len(long_name) + 2)
        self.assertLessEqual(w_after, 100)
