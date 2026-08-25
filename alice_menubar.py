"""ALICE in der macOS-Menüleiste.

Zeigt auf einen Blick, ob ALICE läuft, und schaltet Sprachsteuerung und
Erinnerungen per Klick um. Die App steuert nur — der eigentliche Dienst läuft
weiter in seinem eigenen Prozess und überlebt das Beenden dieser App.

    python3 alice_menubar.py
"""

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    import rumps
except ImportError:
    sys.exit("rumps fehlt: python3 -m pip install rumps")

PROJECT_ROOT = Path(__file__).resolve().parent
CTL = PROJECT_ROOT / "alice_ctl.py"
LOG_FILE = PROJECT_ROOT / ".run" / "alice.log"

HOST = "127.0.0.1"
PORT = 8000
BASE_URL = f"http://{HOST}:{PORT}"
REFRESH_SECONDS = 5

# Der Titel in der Leiste zeigt den Zustand ohne Aufklappen.
ICON_OFF = "○ ALICE"
ICON_ON = "● ALICE"
ICON_LISTENING = "◉ ALICE"
ICON_SPEAKING = "◍ ALICE"


def api(path, method="GET", timeout=3):
    request = urllib.request.Request(f"{BASE_URL}{path}", method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def project_python():
    """Interpreter, in dem ALICEs Abhängigkeiten liegen.

    Nicht ``sys.executable`` verwenden: pyobjc startet diese App durch
    ``Python.app`` neu, danach zeigt sys.executable auf den System-Python —
    dem fastapi und uvicorn fehlen, der Dienst würde sofort wieder sterben.
    """
    for candidate in (".venv-2", ".venv-1", ".venv", "venv", "env"):
        interpreter = PROJECT_ROOT / candidate / "bin" / "python"
        if interpreter.exists():
            return str(interpreter)
    return sys.executable


def run_ctl(*args):
    """Ruft alice_ctl.py mit dem Interpreter des Projekts auf."""
    return subprocess.run(
        [project_python(), str(CTL), *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )


class AliceMenuBar(rumps.App):
    def __init__(self):
        super().__init__(ICON_OFF, quit_button=None)
        self.status_item = rumps.MenuItem("Dienst: wird geprüft…")
        self.next_item = rumps.MenuItem("—")
        self.voice_item = rumps.MenuItem("Sprachsteuerung", callback=self.toggle_voice)
        self.reminders_item = rumps.MenuItem("Erinnerungen", callback=self.toggle_reminders)
        self.power_item = rumps.MenuItem("ALICE starten", callback=self.toggle_service)

        self.menu = [
            self.status_item,
            self.next_item,
            None,
            self.voice_item,
            self.reminders_item,
            None,
            self.power_item,
            None,
            rumps.MenuItem("Web-App öffnen", callback=self.open_web),
            rumps.MenuItem("Protokoll öffnen", callback=self.open_log),
            None,
            rumps.MenuItem("Menüleiste beenden", callback=self.quit_app),
        ]
        self.status = {}
        self.refresh(None)

    # --- Zustand ---------------------------------------------------------

    def fetch_status(self):
        try:
            return api("/api/assistant/status")
        except Exception:
            return {"service_running": False}

    @rumps.timer(REFRESH_SECONDS)
    def refresh(self, _sender):
        self.status = self.fetch_status()
        running = bool(self.status.get("service_running"))

        if not running:
            self.title = ICON_OFF
            self.status_item.title = "Dienst: aus"
            self.next_item.title = "—"
            self.voice_item.state = False
            self.reminders_item.state = False
            self.power_item.title = "ALICE starten"
            return

        voice = bool(self.status.get("voice_running"))
        if self.status.get("voice_speaking"):
            self.title = ICON_SPEAKING
        elif voice:
            self.title = ICON_LISTENING
        else:
            self.title = ICON_ON

        self.status_item.title = "Dienst: läuft"
        pending = self.status.get("pending_alerts") or 0
        if pending and self.status.get("next_alert"):
            self.next_item.title = (
                f"Nächste: {self.status['next_alert']} — {self.status.get('next_alert_text', '')}"
            )
        elif pending:
            self.next_item.title = f"{pending} Erinnerungen geplant"
        else:
            self.next_item.title = "Keine Erinnerungen geplant"

        self.voice_item.state = voice
        self.reminders_item.state = bool(self.status.get("reminders_running"))
        self.power_item.title = "ALICE ausschalten"

    # --- Aktionen --------------------------------------------------------

    def _toggle(self, name, item, label):
        if not self.status.get("service_running"):
            rumps.notification("ALICE", "Dienst ist aus", "Starte ALICE zuerst.")
            return
        action = "stop" if item.state else "start"
        try:
            self.status = api(f"/api/assistant/{name}/{action}", method="POST", timeout=15)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("detail", str(exc))
            except Exception:
                detail = str(exc)
            rumps.notification("ALICE", f"{label} nicht möglich", detail)
        except Exception as exc:
            rumps.notification("ALICE", f"{label} nicht möglich", str(exc))
        self.refresh(None)

    def toggle_voice(self, _sender):
        self._toggle("voice", self.voice_item, "Sprachsteuerung")

    def toggle_reminders(self, _sender):
        self._toggle("reminders", self.reminders_item, "Erinnerungen")

    def toggle_service(self, _sender):
        if self.status.get("service_running"):
            self.status_item.title = "Dienst: wird beendet…"
            result = run_ctl("stop")
            self.refresh(None)
            if result.returncode != 0:
                self._show_problem("Beenden fehlgeschlagen", result)
            return

        self.status_item.title = "Dienst: startet…"
        result = run_ctl("start")
        self.refresh(None)
        if result.returncode != 0:
            # Der Fehler gehört ins Menü, nicht nur in eine Mitteilung: die
            # Mitteilungsfreigabe fehlt oft, dann wirkt der Knopf funktionslos.
            self._show_problem("Start fehlgeschlagen", result)

    def _show_problem(self, headline, result):
        detail = (result.stdout or result.stderr or "").strip().splitlines()
        detail = detail[-1] if detail else "Keine Ausgabe. Protokoll ansehen."
        self.status_item.title = f"Dienst: {headline}"
        self.next_item.title = detail[:70]
        rumps.notification("ALICE", headline, detail[:200])

    def open_web(self, _sender):
        subprocess.Popen(["open", BASE_URL])

    def open_log(self, _sender):
        if LOG_FILE.exists():
            subprocess.Popen(["open", "-a", "Console", str(LOG_FILE)])
        else:
            rumps.notification("ALICE", "Kein Protokoll", "Noch nichts aufgezeichnet.")

    def quit_app(self, _sender):
        # Beendet nur die Menüleiste, nicht den Dienst.
        rumps.quit_application()


if __name__ == "__main__":
    AliceMenuBar().run()
