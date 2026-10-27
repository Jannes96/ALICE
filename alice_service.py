"""ALICE als Hintergrunddienst starten.

Startet die Web-App, den Erinnerungsdienst und optional die Sprachsteuerung
in einem Prozess. Alle drei teilen sich dasselbe Brain, damit Memory-Zugriffe
nicht miteinander kollidieren.

Direkt starten:

    python3 alice_service.py --voice

Im Alltag läuft das über ``alice_ctl.py start`` im Hintergrund.
"""

import argparse
import os
import signal
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
WEB_ROOT = PROJECT_ROOT / "web"
for path in (PROJECT_ROOT, WEB_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from brain import log_status  # noqa: E402
from assistant import Assistant  # noqa: E402


def build_parser():
    parser = argparse.ArgumentParser(description="ALICE als Hintergrunddienst starten.")
    parser.add_argument("--host", default=os.getenv("ALICE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("ALICE_PORT", "8000")))
    parser.add_argument(
        "--voice",
        action="store_true",
        default=os.getenv("ALICE_VOICE_ENABLED", "").lower() in ("1", "true", "yes"),
        help="Sprachsteuerung direkt beim Start aktivieren.",
    )
    parser.add_argument(
        "--no-reminders",
        action="store_true",
        help="Erinnerungsdienst nicht starten.",
    )
    parser.add_argument(
        "--wake-model",
        default=os.getenv("ALICE_WAKE_MODEL", "hey_jarvis"),
        help="Lokales Weckwort-Modell (openWakeWord). Standard: hey_jarvis.",
    )
    parser.add_argument(
        "--ntfy-topic",
        default=os.getenv("ALICE_NTFY_TOPIC", ""),
        help="Optionales ntfy.sh-Topic für Push-Nachrichten aufs Handy.",
    )
    parser.add_argument(
        "--quiet-reminders",
        action="store_true",
        help="Erinnerungen nicht vorlesen, nur als Mitteilung zeigen.",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    import web_app
    import uvicorn

    assistant = Assistant(
        web_app.brain,
        ntfy_topic=args.ntfy_topic,
        wake_model=args.wake_model,
        speak_reminders=not args.quiet_reminders,
    )
    # Die Web-App steuert denselben Assistenten über /api/assistant/*.
    web_app.assistant = assistant

    if not args.no_reminders:
        assistant.start_reminders()
    if args.voice:
        try:
            assistant.start_voice()
        except Exception as exc:
            log_status(f"Sprachsteuerung konnte nicht starten: {exc}")
            log_status("Der Dienst läuft trotzdem weiter, Sprache lässt sich später zuschalten.")

    def shutdown(signum, _frame):
        log_status(f"Signal {signum} empfangen, ALICE fährt herunter.")
        assistant.stop_all()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    log_status(f"ALICE läuft auf http://{args.host}:{args.port}")
    try:
        uvicorn.run(web_app.app, host=args.host, port=args.port, log_level="warning")
    finally:
        assistant.stop_all()


if __name__ == "__main__":
    main()
