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
GENERATED_ROOT = WEB_ROOT / "generated"
SETTINGS_PATH = WEB_ROOT / "alice_settings.json"
SECRET_KEYS = ("OPENAI_API_KEY", "GEMINI_API_KEY", "FISH_API_KEY", "FISH_VOICE_ID")


class ChatRequest(BaseModel):
    message: str
    read_aloud: bool = False
    tts_mode: str = "browser"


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
    gemini_api_key: str = ""
    fish_api_key: str = ""
    fish_voice_id: str = ""
    openai_model: str = ""
    gemini_model: str = ""
    ai_provider: str = "auto"
    tts_mode: str = "browser"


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
    gemini_api_key = get_config_value(settings, "GEMINI_API_KEY")
    openai_api_key = get_config_value(settings, "OPENAI_API_KEY")
    return AliceBrain(
        gemini_api_key=gemini_api_key,
        gemini_model=get_config_value(settings, "GEMINI_MODEL"),
        openai_api_key=openai_api_key,
        openai_model=get_config_value(settings, "OPENAI_MODEL"),
        preferred_provider=get_config_value(settings, "AI_PROVIDER", "auto"),
        memory_path=str(PROJECT_ROOT / "memory" / "alice.json"),
    )


def apply_voice_settings():
    settings = load_settings()
    for key in ("FISH_API_KEY", "FISH_VOICE_ID", "FISH_MODEL"):
        value = get_config_value(settings, key)
        if value:
            os.environ[key] = value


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
GENERATED_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/generated", StaticFiles(directory=GENERATED_ROOT), name="generated")
apply_voice_settings()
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


def create_fish_audio_bytes(text):
    spoken_text = brain._clean_spoken_text(text)
    if not spoken_text or not brain.fish_api_key:
        return None

    payload = {
        "text": spoken_text,
        "format": "mp3",
        "mp3_bitrate": 128,
        "normalize": True,
    }
    if brain.fish_voice_id:
        payload["reference_id"] = brain.fish_voice_id

    request = urllib.request.Request(
        "https://api.fish.audio/v1/tts",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {brain.fish_api_key}",
            "Content-Type": "application/json",
            "model": brain.fish_model,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Fish.Audio HTTP {exc.code}: {error_body}") from exc


def prune_generated_audio(keep=20):
    """Hält den generated-Ordner klein; alte Antworten braucht niemand mehr."""
    try:
        files = sorted(
            GENERATED_ROOT.glob("alice_*.mp3"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for stale in files[keep:]:
            stale.unlink(missing_ok=True)
    except Exception as exc:
        print(f"Aufräumen der Audiodateien fehlgeschlagen: {exc}", flush=True)


def wants_fish_audio(reply, read_aloud, tts_mode):
    return bool(
        read_aloud
        and tts_mode == "fish"
        and brain.fish_api_key
        and reply
        and not reply.startswith("Fehler:")
    )


def render_fish_audio(reply):
    """Erzeugt die MP3 und gibt ihre URL zurück, damit der Browser sie abspielt.

    Bewusst keine Wiedergabe auf dem Server: der Ton soll auf dem Gerät
    herauskommen, an dem gerade jemand sitzt, nicht auf dem Host-Rechner.
    """
    audio_bytes = create_fish_audio_bytes(reply)
    if not audio_bytes:
        return None
    filename = f"alice_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.mp3"
    (GENERATED_ROOT / filename).write_bytes(audio_bytes)
    prune_generated_audio()
    return f"/generated/{filename}"


def build_audio_curve(text, audio_bytes=None):
    words = [word.strip(".,!?;:()[]{}\"'").lower() for word in text.split()]
    words = [word for word in words if word]
    if not words:
        return []

    curve = []
    vowels = "aeiouäöüy"
    byte_factor = min(1.0, (len(audio_bytes or b"") / 120000) if audio_bytes else 0.55)
    for word in words:
        vowel_count = sum(1 for char in word if char in vowels)
        syllables = max(1, min(4, vowel_count))
        base = min(1.0, 0.28 + len(word) / 18 + syllables * 0.08 + byte_factor * 0.18)
        if word in {"und", "oder", "der", "die", "das", "ein", "eine", "ich", "du"}:
            base *= 0.62
        for index in range(syllables):
            accent = 1.0 if index == 0 else 0.72
            curve.extend(
                [
                    round(base * 0.22, 3),
                    round(min(1.0, base * accent), 3),
                    round(base * 0.42, 3),
                ]
            )
        curve.append(0.12)

    if text.rstrip().endswith("?"):
        curve.extend([0.24, 0.52, 0.82, 0.44])
    elif text.rstrip().endswith("!"):
        curve.extend([0.35, 0.9, 0.7, 0.22])
    return curve[:180]


def sse_event(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return FileResponse(STATIC_ROOT / "index.html")


@app.get("/api/state")
def state():
    return {
        "prefs": brain.memory.get("prefs", {}),
        "history": brain.memory.get("history", []),
        "reminders": brain.get_user_reminders(),
        "appointments": brain.get_user_appointments(),
        "todos": brain.get_user_todos(),
        "alerts": brain.get_user_alerts(),
    }


@app.get("/api/settings")
def get_settings():
    settings = load_settings()
    return {
        "openai_api_key": mask_secret(get_config_value(settings, "OPENAI_API_KEY")),
        "gemini_api_key": mask_secret(get_config_value(settings, "GEMINI_API_KEY")),
        "fish_api_key": mask_secret(get_config_value(settings, "FISH_API_KEY")),
        "fish_voice_id": mask_secret(get_config_value(settings, "FISH_VOICE_ID")),
        "openai_model": get_config_value(settings, "OPENAI_MODEL", "gpt-5.4-nano"),
        "gemini_model": get_config_value(settings, "GEMINI_MODEL", "gemini-2.5-flash"),
        "ai_provider": get_config_value(settings, "AI_PROVIDER", "auto"),
        "tts_mode": get_config_value(settings, "TTS_MODE", "browser"),
    }


@app.post("/api/settings")
def update_settings(request: SettingsRequest):
    global brain

    current = load_settings()
    updates = {
        "OPENAI_API_KEY": request.openai_api_key.strip(),
        "GEMINI_API_KEY": request.gemini_api_key.strip(),
        "FISH_API_KEY": request.fish_api_key.strip(),
        "FISH_VOICE_ID": request.fish_voice_id.strip(),
        "OPENAI_MODEL": request.openai_model.strip(),
        "GEMINI_MODEL": request.gemini_model.strip(),
        "AI_PROVIDER": request.ai_provider.strip() or "auto",
        "TTS_MODE": request.tts_mode.strip() or "browser",
    }
    for key, value in updates.items():
        if key in SECRET_KEYS and is_masked_secret(value):
            continue
        if value:
            current[key] = value

    save_settings(current)
    apply_voice_settings()
    brain = create_brain()
    return get_settings()


@app.post("/api/chat")
def chat(request: ChatRequest):
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Nachricht fehlt.")
    reply = brain.get_response(message)
    audio_curve = build_audio_curve(reply) if request.read_aloud else []
    audio_url = None
    if wants_fish_audio(reply, request.read_aloud, request.tts_mode):
        try:
            audio_url = render_fish_audio(reply)
        except Exception as exc:
            print(f"Fish.Audio fehlgeschlagen: {exc}", flush=True)
    return {
        "reply": reply,
        "audio_curve": audio_curve,
        "spoken_text": brain._clean_spoken_text(reply) if request.read_aloud else "",
        "audio_url": audio_url,
        "state": state(),
        "model_route": brain.last_model_route,
    }


@app.get("/api/chat/stream")
def chat_stream(message: str, read_aloud: bool = False, tts_mode: str = "browser"):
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
            audio_pending = wants_fish_audio(reply, read_aloud, tts_mode)
            # "done" geht sofort raus: die Oberfläche ist damit wieder bedienbar,
            # auch wenn Fish.Audio danach noch ein paar Sekunden braucht.
            yield sse_event(
                "done",
                {
                    "reply": reply,
                    "audio_curve": build_audio_curve(reply) if read_aloud else [],
                    # Die Browser-Stimme soll dieselbe aufbereitete Fassung
                    # sprechen wie Fish.Audio, statt Ziffern vorzulesen.
                    "spoken_text": brain._clean_spoken_text(reply) if read_aloud else "",
                    "audio_pending": audio_pending,
                    "state": state(),
                    "model_route": brain.last_model_route,
                },
            )
            if audio_pending:
                try:
                    audio_url = render_fish_audio(reply)
                except Exception as exc:
                    print(f"Fish.Audio fehlgeschlagen: {exc}", flush=True)
                    audio_url = None
                if audio_url:
                    yield sse_event("audio", {"url": audio_url})
                else:
                    yield sse_event("audio_error", {"message": "Fish.Audio nicht verfügbar."})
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


@app.post("/api/assistant/voice/start")
def assistant_voice_start():
    active = require_assistant()
    try:
        active.start_voice()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"service_running": True, **active.status()}


@app.post("/api/assistant/voice/stop")
def assistant_voice_stop():
    require_assistant().stop_voice()
    return {"service_running": True, **assistant.status()}


@app.get("/api/assistant/microphones")
def assistant_microphones():
    return {"devices": [{"index": i, "name": n} for i, n in brain.list_microphones()]}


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


@app.post("/api/reminders")
def add_reminder(request: ReminderRequest):
    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Erinnerung fehlt.")
    brain.add_user_reminder(text)
    return state()


@app.post("/api/appointments")
def add_appointment(request: AppointmentRequest):
    title = request.title.strip()
    date = request.date.strip()
    if not title or not date:
        raise HTTPException(status_code=400, detail="Titel und Datum sind erforderlich.")
    brain.add_user_appointment(title, date, request.note.strip())
    return state()


@app.post("/api/todos")
def add_todo(request: TodoRequest):
    title = request.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="To-do fehlt.")
    brain.add_user_todo(title, request.date.strip(), request.note.strip())
    return state()


@app.post("/api/profile")
def update_profile(request: ProfileRequest):
    if request.name.strip():
        brain.set_user_info("name", request.name.strip())
    if request.studium.strip():
        brain.set_user_info("studium", request.studium.strip())
    return state()


@app.post("/api/profile-info")
def set_profile_info(request: ProfileInfoRequest):
    key = request.key.strip()
    value = request.value.strip()
    if not key or not value:
        raise HTTPException(status_code=400, detail="Name und Wert sind erforderlich.")
    if key in ("appointments", "todos", "reminders", "history"):
        raise HTTPException(status_code=400, detail="Dieser Profilname ist reserviert.")
    brain.set_user_info(key, value)
    return state()


@app.delete("/api/profile-info/{key}")
def delete_profile_info(key: str):
    prefs = brain.memory.get("prefs", {})
    if key not in prefs or key in ("appointments", "todos", "reminders"):
        raise HTTPException(status_code=404, detail="Profilinfo nicht gefunden.")
    prefs.pop(key)
    brain.memory["prefs"] = prefs
    save_memory(brain.memory_path, brain.memory)
    return state()


@app.delete("/api/reminders/{index}")
def delete_reminder(index: int):
    reminders = brain.memory.get("prefs", {}).get("reminders", [])
    if index < 0 or index >= len(reminders):
        raise HTTPException(status_code=404, detail="Erinnerung nicht gefunden.")
    reminders.pop(index)
    brain.memory["prefs"]["reminders"] = reminders
    save_memory(brain.memory_path, brain.memory)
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


@app.patch("/api/todos/{index}/toggle")
def toggle_todo(index: int):
    todos = brain.memory.get("prefs", {}).get("todos", [])
    if index < 0 or index >= len(todos):
        raise HTTPException(status_code=404, detail="To-do nicht gefunden.")
    todos[index]["done"] = not bool(todos[index].get("done"))
    brain.memory["prefs"]["todos"] = todos
    save_memory(brain.memory_path, brain.memory)
    return state()


@app.delete("/api/todos/{index}")
def delete_todo(index: int):
    todos = brain.memory.get("prefs", {}).get("todos", [])
    if index < 0 or index >= len(todos):
        raise HTTPException(status_code=404, detail="To-do nicht gefunden.")
    todos.pop(index)
    brain.memory["prefs"]["todos"] = todos
    save_memory(brain.memory_path, brain.memory)
    return state()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("web_app:app", host="127.0.0.1", port=8000, reload=True)
