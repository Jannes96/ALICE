"""ALICE an- und ausschalten.

    python3 alice_ctl.py start     # Dienst im Hintergrund starten
    python3 alice_ctl.py stop      # Dienst beenden
    python3 alice_ctl.py status    # Läuft sie? Was ist geplant?
    python3 alice_ctl.py restart
    python3 alice_ctl.py logs      # letzte Zeilen des Protokolls

    python3 alice_ctl.py voice on|off      # Sprachsteuerung umschalten
    python3 alice_ctl.py reminders on|off  # Erinnerungsdienst umschalten

Alles, was den laufenden Dienst umschaltet, geht über seine HTTP-API —
deshalb muss ALICE dafür gestartet sein.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
RUN_DIR = PROJECT_ROOT / ".run"
PID_FILE = RUN_DIR / "alice.pid"
LOG_FILE = RUN_DIR / "alice.log"
DEFAULT_PORT = int(os.getenv("ALICE_PORT", "8000"))
DEFAULT_HOST = os.getenv("ALICE_HOST", "127.0.0.1")


def base_url(port=None):
    return f"http://{DEFAULT_HOST}:{port or DEFAULT_PORT}"


def read_pid():
    if not PID_FILE.exists():
        return None
    try:
        return int(PID_FILE.read_text().strip())
    except ValueError:
        return None


def process_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_pid():
    """PID des laufenden Dienstes, oder None. Räumt verwaiste PID-Dateien auf."""
    pid = read_pid()
    if pid and process_alive(pid):
        return pid
    if PID_FILE.exists():
        PID_FILE.unlink(missing_ok=True)
    return None


def api_call(path, method="GET", port=None, timeout=5):
    request = urllib.request.Request(f"{base_url(port)}{path}", method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

def project_python():
    """Interpreter mit ALICEs Abhängigkeiten. sys.executable taugt nicht:
    pyobjc startet die Menüleiste durch Python.app neu."""
    for candidate in (".venv-2", ".venv-1", ".venv", "venv"):
        interpreter = PROJECT_ROOT / candidate / "bin" / "python"
        if interpreter.exists():
            return str(interpreter)
    return sys.executable

def cmd_start(args):
    pid = running_pid()
    if pid:
        print(f"ALICE läuft bereits (PID {pid}) auf {base_url(args.port)}")
        return 0

    RUN_DIR.mkdir(exist_ok=True)
    command = [project_python(), str(PROJECT_ROOT / "alice_service.py"),
               "--host", DEFAULT_HOST, "--port", str(args.port)]
    if args.voice:
        command.append("--voice")
    if args.ntfy_topic:
        command += ["--ntfy-topic", args.ntfy_topic]

    with LOG_FILE.open("a", encoding="utf-8") as log:
        log.write(f"\n=== Start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        log.flush()
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=str(PROJECT_ROOT),
            start_new_session=True,   # überlebt das Schließen des Terminals
        )
    PID_FILE.write_text(str(process.pid))

    for _ in range(30):
        time.sleep(0.4)
        if process.poll() is not None:
            print("ALICE konnte nicht starten. Letzte Zeilen:\n")
            print(tail_log(20))
            PID_FILE.unlink(missing_ok=True)
            return 1
        try:
            api_call("/api/assistant/status", port=args.port, timeout=2)
            print(f"ALICE läuft (PID {process.pid}) auf {base_url(args.port)}")
            if args.voice:
                print("Sprachsteuerung: aktiviert")
            return 0
        except Exception:
            continue

    print(f"ALICE wurde gestartet (PID {process.pid}), antwortet aber noch nicht.")
    print(f"Protokoll: {LOG_FILE}")
    return 0


def cmd_stop(args):
    pid = running_pid()
    if not pid:
        print("ALICE läuft nicht.")
        return 0
    os.kill(pid, signal.SIGTERM)
    for _ in range(25):
        time.sleep(0.2)
        if not process_alive(pid):
            PID_FILE.unlink(missing_ok=True)
            print("ALICE ist aus.")
            return 0
    os.kill(pid, signal.SIGKILL)
    PID_FILE.unlink(missing_ok=True)
    print("ALICE reagierte nicht und wurde hart beendet.")
    return 0


def cmd_restart(args):
    cmd_stop(args)
    time.sleep(0.5)
    return cmd_start(args)


def cmd_status(args):
    pid = running_pid()
    if not pid:
        print("ALICE: aus")
        return 0
    print(f"ALICE: an (PID {pid}, {base_url(args.port)})")
    try:
        status = api_call("/api/assistant/status", port=args.port)
    except Exception as exc:
        print(f"  Status nicht abrufbar: {exc}")
        return 1

    print(f"  Erinnerungsdienst: {'an' if status['reminders_running'] else 'aus'}"
          f" ({status['reminders_fired']} ausgelöst)")
    if status.get("pending_alerts"):
        print(f"  Geplant: {status['pending_alerts']}"
              f" — nächste: {status.get('next_alert')} ({status.get('next_alert_text')})")
    else:
        print("  Geplant: keine Erinnerungen")
    print(f"  Sprachsteuerung: {'an' if status['voice_running'] else 'aus'}"
          f" (Weckwort-Modell '{status.get('voice_wake_model', '?')}',"
          f" {status.get('voice_wakes', 0)}x geweckt, {status['voice_exchanges']} Antworten)")
    if status.get("microphone"):
        print(f"  Mikrofon: {status['microphone']} (Pegel {status.get('mic_level', 0)})")
    if status.get("voice_error"):
        print(f"    Hinweis: {status['voice_error']}")
    print(f"  Push aufs Handy: {'an' if status['push_enabled'] else 'aus'}")
    return 0


def cmd_toggle(args, name):
    action = "start" if args.state == "on" else "stop"
    try:
        status = api_call(f"/api/assistant/{name}/{action}", method="POST", port=args.port)
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read().decode("utf-8")).get("detail", str(exc))
        print(f"Fehlgeschlagen: {detail}")
        return 1
    except Exception:
        print("ALICE läuft nicht — starte sie zuerst mit: python3 alice_ctl.py start")
        return 1
    key = "voice_running" if name == "voice" else "reminders_running"
    label = "Sprachsteuerung" if name == "voice" else "Erinnerungsdienst"
    print(f"{label}: {'an' if status[key] else 'aus'}")
    if name == "voice" and status.get("voice_error"):
        print(f"  Hinweis: {status['voice_error']}")
    return 0


def tail_log(lines=30):
    if not LOG_FILE.exists():
        return "(noch kein Protokoll)"
    content = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(content[-lines:])


def cmd_logs(args):
    print(tail_log(args.lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="ALICE an- und ausschalten.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="Dienst im Hintergrund starten")
    start.add_argument("--voice", action="store_true", help="Sprachsteuerung mitstarten")
    start.add_argument("--ntfy-topic", default=os.getenv("ALICE_NTFY_TOPIC", ""))
    start.set_defaults(func=cmd_start)

    sub.add_parser("stop", help="Dienst beenden").set_defaults(func=cmd_stop)
    sub.add_parser("status", help="Status anzeigen").set_defaults(func=cmd_status)

    restart = sub.add_parser("restart", help="Dienst neu starten")
    restart.add_argument("--voice", action="store_true")
    restart.add_argument("--ntfy-topic", default=os.getenv("ALICE_NTFY_TOPIC", ""))
    restart.set_defaults(func=cmd_restart)

    logs = sub.add_parser("logs", help="Protokoll anzeigen")
    logs.add_argument("-n", "--lines", type=int, default=30)
    logs.set_defaults(func=cmd_logs)

    voice = sub.add_parser("voice", help="Sprachsteuerung umschalten")
    voice.add_argument("state", choices=["on", "off"])
    voice.set_defaults(func=lambda a: cmd_toggle(a, "voice"))

    reminders = sub.add_parser("reminders", help="Erinnerungsdienst umschalten")
    reminders.add_argument("state", choices=["on", "off"])
    reminders.set_defaults(func=lambda a: cmd_toggle(a, "reminders"))

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
