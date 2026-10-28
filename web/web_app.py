import os
import sys
import json
import shutil
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from brain import AliceBrain
from database import delete_alert, save_memory


WEB_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = WEB_ROOT / "static"
SETTINGS_PATH = WEB_ROOT / "alice_settings.json"
SECRET_KEYS = ("OPENAI_API_KEY",)


class ChatRequest(BaseModel):
    message: str


class ReminderRequest(BaseModel):
    text: str


class AppointmentRequest(BaseModel):
    title: str
    date: str
    note: str = ""


class TodoRequest(BaseModel):
    title: str
    date: str = ""
    note: str = ""


class ProfileRequest(BaseModel):
    name: str = ""
    studium: str = ""


class ProfileInfoRequest(BaseModel):
    key: str
    value: str


class AlertRequest(BaseModel):
    text: str
    due: str


class SettingsRequest(BaseModel):
    openai_api_key: str = ""
    openai_model: str = ""


def load_settings():
    if not SETTINGS_PATH.exists():
        return {}
    try:
        with SETTINGS_PATH.open("r", encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(settings):
    safe_settings = {key: value for key, value in settings.items() if isinstance(value, str)}
    with SETTINGS_PATH.open("w", encoding="utf-8") as file:
        json.dump(safe_settings, file, ensure_ascii=False, indent=2)


def get_config_value(settings, key, default=""):
    value = settings.get(key) or os.getenv(key, default)
    if isinstance(value, str) and "•" in value:
        return default
    return value


def mask_secret(value):
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"{value[:4]}••••{value[-4:]}"


def is_masked_secret(value):
    return "•" in value


def create_brain():
    settings = load_settings()
    return AliceBrain(
        openai_api_key=get_config_value(settings, "OPENAI_API_KEY"),
        openai_model=get_config_value(settings, "OPENAI_MODEL"),
        memory_path=str(PROJECT_ROOT / "memory" / "alice.json"),
    )


app = FastAPI(title="ALICE Web")
class FreshStaticFiles(StaticFiles):
    """Statische Dateien immer gegen den Server prüfen lassen.

    Ohne das liefert der Browser CSS und JS aus dem Cache aus und Änderungen
    an der Oberfläche werden erst nach einem harten Neuladen sichtbar — was
    beim Entwickeln zu falschen Schlüssen führt.
    """

    def is_not_modified(self, response_headers, request_headers):
        return False

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


app.mount("/static", FreshStaticFiles(directory=STATIC_ROOT), name="static")
brain = create_brain()
# Wird von alice_service.py gesetzt, wenn ALICE als Hintergrunddienst läuft.
# Beim reinen `python3 web_app.py` bleibt es None und die Steuerung ist inaktiv.
assistant = None


def require_assistant():
    if assistant is None:
        raise HTTPException(
            status_code=503,
            detail="Der Hintergrunddienst läuft nicht. Starte ihn mit: python3 alice_ctl.py start",
        )
    return assistant


def sse_event(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return FileResponse(STATIC_ROOT / "index.html")


@app.get("/api/state")
def state():
    return {
        "appointments": brain.get_user_appointments(),
        "alerts": brain.get_user_alerts(),
    }


@app.get("/api/settings")
def get_settings():
    settings = load_settings()
    return {
        "openai_api_key": mask_secret(get_config_value(settings, "OPENAI_API_KEY")),
        "openai_model": get_config_value(settings, "OPENAI_MODEL", "gpt-5.4-nano"),
    }


@app.post("/api/settings")
def update_settings(request: SettingsRequest):
    global brain

    current = load_settings()
    updates = {
        "OPENAI_API_KEY": request.openai_api_key.strip(),
        "OPENAI_MODEL": request.openai_model.strip(),
    }
    for key, value in updates.items():
        if key in SECRET_KEYS and is_masked_secret(value):
            continue
        if value:
            current[key] = value

    save_settings(current)
    brain = create_brain()
    return get_settings()


@app.post("/api/chat")
def chat(request: ChatRequest):
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Nachricht fehlt.")
    reply = brain.get_response(message)
    return {
        "reply": reply,
        "state": state(),
        "model_route": brain.last_model_route,
    }


@app.get("/api/chat/stream")
def chat_stream(message: str):
    message = message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Nachricht fehlt.")

    def events():
        chunks = []
        try:
            yield sse_event("status", {"message": "started"})
            for chunk in brain.stream_response(message):
                chunks.append(chunk)
                yield sse_event("delta", {"text": chunk})
            reply = "".join(chunks)
            yield sse_event(
                "done",
                {
                    "reply": reply,
                    "state": state(),
                    "model_route": brain.last_model_route,
                },
            )
            yield sse_event("end", {})
        except Exception as exc:
            yield sse_event("server_error", {"message": str(exc)})

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/api/assistant/status")
def assistant_status():
    if assistant is None:
        return {
            "service_running": False,
            "reminders_running": False,
            "voice_running": False,
            "voice_wake_model": os.getenv("ALICE_WAKE_MODEL", "hey_jarvis"),
            "microphone": "noch nicht gewählt",
            "mic_level": 0,
            "voice_exchanges": 0,
            "reminders_fired": 0,
            "pending_alerts": len(
                [a for a in brain.get_user_alerts() if not a.get("fired")]
            ),
            "next_alert": None,
            "next_alert_text": None,
            "push_enabled": False,
            "voice_error": "",
        }
    return {"service_running": True, **assistant.status()}


@app.post("/api/assistant/reminders/start")
def assistant_reminders_start():
    require_assistant().start_reminders()
    return {"service_running": True, **assistant.status()}


@app.post("/api/assistant/reminders/stop")
def assistant_reminders_stop():
    require_assistant().stop_reminders()
    return {"service_running": True, **assistant.status()}


@app.get("/api/alerts")
def list_alerts():
    return {"alerts": brain.get_user_alerts()}


@app.post("/api/alerts")
def create_alert(request: AlertRequest):
    text = request.text.strip()
    due = request.due.strip()
    if not text or not due:
        raise HTTPException(status_code=400, detail="Text und Zeitpunkt sind erforderlich.")
    parsed = brain._parse_memory_date(due)
    if parsed is None:
        raise HTTPException(status_code=400, detail="Zeitpunkt bitte als TT.MM.JJJJ HH:MM angeben.")
    brain.add_user_alert(text, parsed.strftime("%d.%m.%Y %H:%M"))
    return {"alerts": brain.get_user_alerts()}


@app.delete("/api/alerts/{index}")
def remove_alert(index: int):
    with brain.memory_lock:
        if not delete_alert(brain.memory, index):
            raise HTTPException(status_code=404, detail="Erinnerung nicht gefunden.")
        save_memory(brain.memory_path, brain.memory)
    return {"alerts": brain.get_user_alerts()}


@app.get("/api/calendar.ics")
def download_calendar():
    ics_path = Path(brain.export_ics_calendar())
    if not ics_path.exists():
        raise HTTPException(status_code=404, detail="Keine Kalenderdatei vorhanden.")
    return FileResponse(ics_path, media_type="text/calendar", filename="alice_calendar.ics")


@app.post("/api/calendar/open")
def open_calendar():
    appointments = brain.get_user_appointments()
    if not appointments:
        raise HTTPException(status_code=400, detail="Keine Termine zum Exportieren vorhanden.")
    ics_path = brain.export_ics_calendar()
    try:
        count = brain.sync_to_macos_calendar()
        return {"ok": True, "mode": "direct", "count": count, "total": len(appointments)}
    except subprocess.TimeoutExpired:
        raise HTTPException(
            status_code=500,
            detail=(
                "Kalender-Zugriff wartet auf Bestätigung. Erlaube in "
                "Systemeinstellungen → Datenschutz → Automation den Zugriff auf 'Kalender' "
                "und versuche es erneut."
            ),
        )
    except Exception as exc:
        # Fallback: ICS im Import-Dialog der Kalender-App öffnen
        if shutil.which("open") is not None:
            subprocess.Popen(["open", ics_path])
            return {"ok": True, "mode": "ics", "detail": str(exc)}
        raise HTTPException(
            status_code=501,
            detail=f"Export fehlgeschlagen: {exc}. Nutze den ICS-Download.",
        )


@app.post("/api/appointments")
def add_appointment(request: AppointmentRequest):
    title = request.title.strip()
    date = request.date.strip()
    if not title or not date:
        raise HTTPException(status_code=400, detail="Titel und Datum sind erforderlich.")
    brain.add_user_appointment(title, date, request.note.strip())
    return state()





@app.delete("/api/appointments/{index}")
def delete_appointment(index: int):
    appointments = brain.memory.get("prefs", {}).get("appointments", [])
    if index < 0 or index >= len(appointments):
        raise HTTPException(status_code=404, detail="Termin nicht gefunden.")
    appointments.pop(index)
    brain.memory["prefs"]["appointments"] = appointments
    save_memory(brain.memory_path, brain.memory)
    brain.export_ics_calendar()
    return state()


