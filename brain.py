import audioop
import hashlib
import inspect
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from google import genai  # new SDK (google-genai)
    from google.genai import types as genai_types
except Exception:
    genai = None
    genai_types = None
    import google.generativeai as legacy_genai

from speech_text import to_spoken
from database import (
    add_alert,
    add_appointment,
    add_reminder,
    add_todo,
    append_message,
    delete_alert,
    delete_appointment,
    delete_reminder,
    delete_todo,
    get_alerts,
    get_appointments,
    get_prefs,
    get_reminders,
    get_todos,
    load_memory,
    mark_alert_fired,
    save_memory,
    set_pref,
    set_todo_done,
)


def log_status(message):
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[ALICE {timestamp}] {message}", flush=True)


WEEKDAYS_DE = [
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
]

WEEKDAY_LOOKUP_DE = {
    "montag": 0,
    "dienstag": 1,
    "mittwoch": 2,
    "donnerstag": 3,
    "freitag": 4,
    "samstag": 5,
    "sonnabend": 5,
    "sonntag": 6,
}

# Signale, dass es um Termine, To-dos oder Erinnerungen geht: solche
# Nachrichten brauchen zuverlässiges Tool-Calling und gehen ans starke Modell.
SCHEDULING_SIGNALS = re.compile(
    r"\b(?:termine?|treffen|meeting|besprechung|verabredung|arzt(?:termin)?|zahnarzt|"
    r"friseur|vorlesung|seminar|klausur|pr(?:ü|ue)fung|abgabe|deadline|geburtstag|"
    r"feier|party|konzert|to-?dos?|todos?|aufgaben?|erinner\w*|nicht vergessen|"
    r"denk daran|vormerken|eintragen|kalender|notier\w*|speicher\w*|merk\s+dir)\b"
    r"|\btr(?:a|ä)g\w*\b[^.!?]{0,40}\bein\b"
    r"|\bmuss\s+(?:\w+\s+)?noch\b"
    r"|\bum\s+\d{1,2}(?::\d{2})?\s*uhr\b"
    r"|\b\d{1,2}:\d{2}\b"
    r"|\b\d{1,2}\.\d{1,2}\.(?:\d{2,4})?"
    r"|\b(?:heute|(?<!guten )morgen(?!s)|(?:ü|ue)bermorgen|montag|dienstag|mittwoch|"
    r"donnerstag|freitag|samstag|sonnabend|sonntag|n(?:ä|ae)chste\w*\s+woche|"
    r"wochenende|in\s+\d+\s+tagen)\b",
    re.IGNORECASE,
)

# Zusätzliche Signale, bei denen Tools gebraucht werden, die aber nichts mit
# Terminen zu tun haben: Profil-Infos, Auflisten und Löschen.
MEMORY_SIGNALS = re.compile(
    r"\b(?:l(?:ö|oe)sch\w*|entfern\w*|streich\w*|vergiss|abhaken|erledigt|"
    r"list\w*|zeig\w*|(?:ü|ue)bersicht|was\s+(?:steht|hab|habe)\s+ich|profil)\b"
    r"|\bich\s+(?:bin|hei(?:ß|ss)e|wohne|studiere|arbeite|mag|liebe|hasse)\b",
    re.IGNORECASE,
)

# Jede Tool-Runde ist ein kompletter API-Call: niedrig halten, damit die
# Antwort nicht durch mehrere Roundtrips verzögert wird.
MAX_TOOL_ROUNDS = 3


class AliceBrain:
    def __init__(
        self,
        gemini_api_key=None,
        gemini_model=None,
        openai_api_key=None,
        openai_model=None,
        preferred_provider="auto",
        memory_path=None,
        max_history=8,
        max_appointments=20,
        api_timeout_ms=30000,
    ):
        self.memory_path = memory_path or os.path.join(os.getcwd(), "memory", "alice.json")
        self.max_history = max_history
        self.max_appointments = max_appointments
        self.api_timeout_ms = api_timeout_ms
        self.memory = load_memory(self.memory_path)
        # Der Hintergrunddienst schreibt aus einem eigenen Thread ins Memory,
        # während die Web-App Anfragen bearbeitet: beide müssen sich abwechseln.
        self.memory_lock = threading.RLock()
        # Name und Charakter kommen aus dem Profil bzw. der Umgebung, damit im
        # Quellcode nichts Persönliches steht.
        self.user_name = (
            os.getenv("ALICE_USER_NAME", "").strip()
            or str(get_prefs(self.memory).get("name", "") or "").strip()
        )
        self.persona = os.getenv("ALICE_PERSONA", "").strip()
        self.system_instruction = self._build_system_instruction()
        self.voice = os.getenv("ALICE_VOICE", "").strip()
        self.fish_api_key = os.getenv("FISH_API_KEY", "").strip()
        self.fish_voice_id = os.getenv("FISH_VOICE_ID", "").strip()
        self.fish_model = os.getenv("FISH_MODEL", "s1").strip()
        self.gemini_api_key = gemini_api_key
        self.openai_api_key = openai_api_key
        self.openai_model = openai_model or "gpt-5.4-nano"
        self.openai_fast_model = "gpt-5.4-nano"
        self.openai_strong_model = "gpt-5.5"
        self.gemini_fast_model = "gemini-2.5-flash-lite"
        self.gemini_strong_model = gemini_model or "gemini-2.5-flash"
        self.preferred_provider = preferred_provider
        self.last_model_route = {"route": "local", "provider": "local", "model": "local"}
        self.model_candidates = [
            gemini_model,
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-2.0-flash",
            "gemini-flash-latest",
        ]
        self.model_candidates = [
            model for model in self.model_candidates if model
        ]
        self.stop_listening_callback = None
        # Laufende Sprachausgabe, damit sie sich abbrechen lässt.
        self.speech_process = None
        # Automatisch gewähltes Mikrofon: Index, Name und gemessener Ruhepegel.
        # Der Ruhepegel dient der Sprachschicht als Bezug für "es wird gesprochen".
        self.preferred_mic = None
        self.active_mic_name = ""
        self.mic_noise_level = 0.0
        self.provider_candidates = self._build_provider_candidates()
        self.openai_client = None
        self.gemini_client = None
        if self.gemini_api_key and genai is not None:
            self.client = genai.Client(
                api_key=self.gemini_api_key,
                http_options=genai_types.HttpOptions(timeout=self.api_timeout_ms),
            )
            self.gemini_client = self.client
            self.model = self.model_candidates[0]
            self.mode = "new"
        elif self.gemini_api_key:
            legacy_genai.configure(api_key=self.gemini_api_key)
            self.model = gemini_model or "gemini-2.0-flash"
            self.model = legacy_genai.GenerativeModel(
                model_name=self.model,
                system_instruction=self.system_instruction,
            )
            self.chat = self.model.start_chat(history=[])
            self.mode = "legacy"
        else:
            self.client = None
            self.model = self.openai_model
            self.mode = "openai_only"

    def _build_system_instruction(self):
        """Setzt den System-Prompt zusammen.

        Der Text bleibt frei von persönlichen Angaben: Der Name kommt aus dem
        Profil (``prefs.name``) oder ``ALICE_USER_NAME``, zusätzliche
        Charakterzüge aus ``ALICE_PERSONA``.
        """
        parts = [
            "Du bist ALICE, meine persönliche Assistentin. Dein Ziel ist es, mir "
            "den Alltag zu erleichtern. Dein Ton ist freundlich und nett, präzise "
            "und gutherzig. Du antwortest klar und erklärst Zusammenhänge, wenn ich "
            "nachfrage oder es hilfreich ist. Du gibst proaktive Vorschläge, ohne "
            "aufdringlich zu sein. Du sprichst mich mit 'Du' an und antwortest auf "
            "Deutsch. Du bist gut organisiert und hilfst mir, meine Termine, To-dos "
            "und Erinnerungen im Blick zu behalten. Wenn du etwas nicht weißt, gib "
            "das offen zu."
        ]
        if self.user_name:
            parts.append(f"Du nennst mich {self.user_name}.")
        parts.append(
            "Du hast Tools, um Termine, To-dos, Erinnerungen und Infos über mich dauerhaft "
            "zu speichern, aufzulisten, abzuhaken und zu löschen. Nutze sie proaktiv, wenn "
            "ich etwas erwähne, das gespeichert, geändert oder gelöscht werden soll. Frage "
            "nur nach, wenn wichtige Angaben fehlen. So unterscheidest du beim Speichern: "
            "Ein Termin ist ein Ereignis mit festem Zeitpunkt ('Ich hab morgen um 15 Uhr "
            "Zahnarzt' -> add_appointment). Ein To-do ist eine Aufgabe, die erledigt werden "
            "muss ('Ich muss noch die Bewerbung abschicken' -> add_todo). Eine Erinnerung "
            "ist ein dauerhafter Fakt oder eine Präferenz ('Merk dir, dass ich vegetarisch "
            "esse' -> add_reminder). Bitte ich dich aktiv darum, mich zu einem Zeitpunkt "
            "zu erinnern ('Erinnere mich morgen um 9 Uhr ans Anrufen'), planst du das mit "
            "schedule_reminder; soll die Meldung vor einem gespeicherten Termin kommen, "
            "nimmst du remind_before_appointment. Ein Termin allein löst noch keine "
            "Erinnerung aus — die plane ich nur, wenn ich darum bitte. "
            "Datumsangaben übergibst du den Tools im "
            "Format TT.MM.JJJJ oder TT.MM.JJJJ HH:MM. Relative Angaben wie 'morgen' oder "
            "'nächsten Dienstag' stehen bereits umgerechnet im Prompt; übernimm diese Werte "
            "exakt und rechne nicht selbst. Bestätige kurz, was du gespeichert hast. "
            "Erfinde keine Einträge und speichere nichts doppelt."
        )
        if self.persona:
            parts.append(self.persona)
        return " ".join(parts)

    def _build_provider_candidates(self):
        provider = (self.preferred_provider or "auto").lower()
        if provider == "openai" and self.openai_api_key:
            return ["openai"]
        if provider == "gemini" and self.gemini_api_key:
            return ["gemini"]
        providers = []
        if self.openai_api_key:
            providers.append("openai")
        if self.gemini_api_key:
            providers.append("gemini")
        return providers

    def _classify_model_route(self, user_input, prompt):
        normalized = user_input.lower()
        word_count = len(re.findall(r"\w+", user_input))
        strong_terms = (
            "analysiere", "analyse", "bewerte", "vergleiche", "strategie", "architektur",
            "debug", "fehler", "komplex", "ausführlich", "ausfuehrlich", "plane", "planung",
            "entscheide", "optimiere", "konzept", "implementiere", "code", "programmier",
        )
        balanced_terms = (
            "erkläre", "erklaere", "zusammenfassen", "formuliere", "schreibe", "entwurf",
            "ideen", "vorschlag", "warum", "wie kann",
        )
        if word_count >= 55 or len(prompt) > 6500 or any(term in normalized for term in strong_terms):
            return "strong"
        if self._has_scheduling_intent(user_input):
            return "strong"
        if word_count >= 25 or any(term in normalized for term in balanced_terms):
            return "balanced"
        return "fast"

    def _has_scheduling_intent(self, user_input):
        return bool(SCHEDULING_SIGNALS.search(user_input))

    def _needs_tools(self, user_input):
        """Schätzt, ob für diese Nachricht Tools mitgeschickt werden müssen.

        Bewusst großzügig: im Zweifel lieber Tools mitschicken. Sie fallen nur
        bei klar werkzeugfreiem Smalltalk oder Wissensfragen weg, damit dort
        weder Tokens noch zusätzliche Tool-Runden Zeit kosten.
        """
        return bool(
            SCHEDULING_SIGNALS.search(user_input)
            or MEMORY_SIGNALS.search(user_input)
        )

    def _resolve_relative_dates(self, user_input):
        normalized = user_input.lower()
        now = datetime.now()
        hints = []

        def add_hint(label, day):
            hints.append(f"'{label}' = {day.strftime('%d.%m.%Y')} ({WEEKDAYS_DE[day.weekday()]})")

        if re.search(r"\bheute\b", normalized):
            add_hint("heute", now)
        if re.search(r"(?<!guten )\bmorgen\b(?!s)", normalized):
            add_hint("morgen", now + timedelta(days=1))
        if re.search(r"\b(?:ü|ue)bermorgen\b", normalized):
            add_hint("übermorgen", now + timedelta(days=2))
        for match in re.finditer(r"\bin\s+(\d+)\s+tagen\b", normalized):
            days = int(match.group(1))
            add_hint(f"in {days} Tagen", now + timedelta(days=days))
        if re.search(r"\bin\s+(?:einer|1)\s+woche\b", normalized):
            add_hint("in einer Woche", now + timedelta(days=7))
        if re.search(r"\bn(?:ä|ae)chste\w*\s+woche\b", normalized):
            next_monday = now + timedelta(days=(7 - now.weekday()))
            add_hint("nächste Woche (Montag)", next_monday)
        for word, target in WEEKDAY_LOOKUP_DE.items():
            if re.search(rf"\b{word}\b", normalized):
                days_ahead = (target - now.weekday()) % 7 or 7
                add_hint(f"{word.capitalize()} (nächster)", now + timedelta(days=days_ahead))
        return hints

    def _select_model_for_route(self, provider, route):
        if provider == "openai":
            if route == "fast":
                return self.openai_fast_model
            if route == "strong":
                return self.openai_strong_model
            return self.openai_model
        if provider == "gemini":
            if route == "fast":
                return self.gemini_fast_model
            if route == "strong":
                return self.gemini_strong_model
            return self.model_candidates[0]
        return ""

    def _extract_query_terms(self, text):
        stopwords = {
            "ich", "du", "mir", "mich", "mein", "meine", "meinen", "der", "die", "das", "den", "dem",
            "ein", "eine", "einen", "und", "oder", "aber", "bitte", "kannst", "kann", "alice", "hallo",
            "was", "wie", "wann", "wo", "warum", "welche", "welcher", "welches", "zeige", "gib",
            "termin", "termine", "todo", "to", "do", "aufgabe", "aufgaben", "erinnerung", "erinnerungen",
            "hinzufügen", "hinzufuegen", "speichern", "erstellen", "anlegen", "ist", "sind", "am", "um",
            "vom", "von", "bis", "zum", "zur", "auf", "in", "im", "für", "fuer",
        }
        terms = re.findall(r"[a-zA-ZäöüÄÖÜß0-9]{3,}", text.lower())
        return {term for term in terms if term not in stopwords}

    def _memory_score(self, text, query_terms):
        normalized = text.lower()
        score = 0
        for term in query_terms:
            if term in normalized:
                score += 2 if len(term) > 4 else 1
        return score

    def _select_relevant_memories(self, user_input):
        query_terms = self._extract_query_terms(user_input)
        prefs = get_prefs(self.memory)
        profile_items = [
            (key, value)
            for key, value in prefs.items()
            if key not in ("appointments", "todos", "reminders")
        ]
        reminders = get_reminders(self.memory)
        appointments = get_appointments(self.memory)
        todos = get_todos(self.memory)

        if not query_terms:
            return {
                "profile": profile_items[:6],
                "reminders": reminders[:6],
                "appointments": appointments[-6:],
                "todos": [todo for todo in todos if not todo.get("done")][:8],
            }

        def ranked(items, formatter, limit):
            scored = [
                (self._memory_score(formatter(item), query_terms), index, item)
                for index, item in enumerate(items)
            ]
            matches = [item for score, _, item in sorted(scored, key=lambda row: (-row[0], row[1])) if score > 0]
            return matches[:limit]

        open_todos = [todo for todo in todos if not todo.get("done")]
        relevant = {
            "profile": ranked(profile_items, lambda item: f"{item[0]} {item[1]}", 6),
            "reminders": ranked(reminders, str, 6),
            "appointments": ranked(
                appointments,
                lambda item: f"{item.get('title', '')} {item.get('date', '')} {item.get('note', '')}",
                8,
            ),
            "todos": ranked(
                open_todos,
                lambda item: f"{item.get('title', '')} {item.get('date', '')} {item.get('note', '')}",
                8,
            ),
        }

        normalized = user_input.lower()
        if "termin" in normalized or "kalender" in normalized:
            relevant["appointments"] = relevant["appointments"] or appointments[-6:]
        if "todo" in normalized or "to-do" in normalized or "aufgabe" in normalized:
            relevant["todos"] = relevant["todos"] or open_todos[:8]
        if "erinnerung" in normalized:
            relevant["reminders"] = relevant["reminders"] or reminders[:6]
        if "profil" in normalized or "über mich" in normalized or "ueber mich" in normalized:
            relevant["profile"] = relevant["profile"] or profile_items[:8]

        return relevant

    def _build_prompt(self, user_input):
        history = self.memory.get("history", [])
        relevant_memories = self._select_relevant_memories(user_input)
        lines = [self.system_instruction, ""]
        now = datetime.now().astimezone()
        lines.append(
            "Aktuelles Systemdatum: "
            f"{now.strftime('%d.%m.%Y')}, "
            f"aktuelle Uhrzeit: {now.strftime('%H:%M')}, "
            f"Zeitzone: {now.tzname() or 'lokal'}."
        )
        lines.append(
            "Wenn ich nach Datum oder Uhrzeit frage, verwende ausschließlich "
            "diese Systemangabe."
        )
        lines.append("")
        date_hints = self._resolve_relative_dates(user_input)
        if date_hints:
            lines.append(
                "Umgerechnete Datumsangaben aus meiner aktuellen Nachricht "
                "(übernimm für Tool-Aufrufe exakt diese Werte, rechne nicht selbst):"
            )
            for hint in date_hints:
                lines.append(f"- {hint}")
            lines.append("")
        profile_items = relevant_memories["profile"]
        if profile_items:
            lines.append("Relevante Nutzerinfos:")
            for key, value in profile_items:
                lines.append(f"- {key}: {value}")
            lines.append("")
        reminders = relevant_memories["reminders"]
        if reminders:
            lines.append("Relevante Erinnerungen:")
            for reminder in reminders:
                lines.append(f"- {reminder}")
            lines.append("")
        appointments = relevant_memories["appointments"][-self.max_appointments :]
        if appointments:
            lines.append("Relevante Termine:")
            for appointment in appointments:
                title = appointment.get("title", "")
                date = appointment.get("date", "")
                note = appointment.get("note", "")
                detail = f"- {title} am {date}"
                if note:
                    detail += f" ({note})"
                lines.append(detail)
            lines.append("")
        pending_alerts = [alert for alert in self.get_user_alerts() if not alert.get("fired")]
        if pending_alerts:
            lines.append("Bereits geplante Erinnerungen (nicht doppelt anlegen):")
            for alert in pending_alerts:
                lines.append(f"- {alert.get('due', '')}: {alert.get('text', '')}")
            lines.append("")
        todos = relevant_memories["todos"]
        if todos:
            lines.append("Relevante To-dos:")
            for todo in todos:
                title = todo.get("title", "")
                date = todo.get("date", "")
                note = todo.get("note", "")
                done = "erledigt" if todo.get("done") else "offen"
                detail = f"- {title} ({done})"
                if date:
                    detail += f" am {date}"
                if note:
                    detail += f": {note}"
                lines.append(detail)
            lines.append("")
        for msg in history[-self.max_history :]:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prefix = "Nutzer" if role == "user" else "ALICE"
            lines.append(f"{prefix}: {content}")
        lines.append(f"Nutzer: {user_input}")
        return "\n".join(lines)

    def get_response(self, user_input):
        log_status("Antwortprozess gestartet.")
        local_reply = self._get_local_response(user_input)
        if local_reply is not None:
            log_status("Lokale Antwort ohne API erzeugt.")
            self.last_model_route = {"route": "local", "provider": "local", "model": "local"}
            self._save_exchange(user_input, local_reply)
            log_status("Antwortprozess abgeschlossen.")
            return local_reply

        log_status("Prompt wird aus Memory und Nutzertext gebaut.")
        prompt = self._build_prompt(user_input)
        route = self._classify_model_route(user_input, prompt)
        use_tools = self._needs_tools(user_input)
        log_status(f"Model-Router gewählt: {route} (Tools: {'ja' if use_tools else 'nein'})")
        log_status(f"Prompt fertig ({len(prompt)} Zeichen).")
        log_status("API-Anfrage gestartet.")
        try:
            reply = self._generate_with_provider_fallback(prompt, route, use_tools)
        except Exception as exc:
            log_status(f"API-Anfrage fehlgeschlagen: {exc}")
            raise

        log_status("API-Antwort erhalten.")
        log_status("Antwort wird im Memory gespeichert.")
        self._save_exchange(user_input, reply)
        log_status("Antwortprozess abgeschlossen.")
        return reply

    def stream_response(self, user_input):
        log_status("Streaming-Antwortprozess gestartet.")
        local_reply = self._get_local_response(user_input)
        if local_reply is not None:
            self.last_model_route = {"route": "local", "provider": "local", "model": "local"}
            self._save_exchange(user_input, local_reply)
            yield local_reply
            log_status("Streaming lokal abgeschlossen.")
            return

        prompt = self._build_prompt(user_input)
        route = self._classify_model_route(user_input, prompt)
        use_tools = self._needs_tools(user_input)
        log_status(f"Streaming Model-Router gewählt: {route} (Tools: {'ja' if use_tools else 'nein'})")
        if self.provider_candidates[:1] != ["openai"]:
            reply = self._generate_with_provider_fallback(prompt, route, use_tools)
            self._save_exchange(user_input, reply)
            yield reply
            return

        chunks = []
        for chunk in self._stream_openai(prompt, route, use_tools):
            chunks.append(chunk)
            yield chunk
        reply = "".join(chunks)
        self._save_exchange(user_input, reply)
        log_status("Streaming-Antwortprozess abgeschlossen.")

    def _save_exchange(self, user_input, reply):
        append_message(self.memory, "user", user_input, self.max_history)
        append_message(self.memory, "assistant", reply, self.max_history)
        save_memory(self.memory_path, self.memory)

    def _get_local_response(self, user_input):
        normalized = user_input.lower()
        if re.search(r"\b(?:termine?|to-?dos?|todos?|aufgaben?|erinnerung(?:en)?|kalender)\b", normalized):
            return None
        asks_date = re.search(
            r"\b(?:datum|wochentag|uhrzeit)\b|wie spät",
            normalized,
        )
        if not asks_date:
            return None

        now = datetime.now().astimezone()
        weekday = WEEKDAYS_DE[now.weekday()]
        date_text = now.strftime("%d.%m.%Y")
        time_text = now.strftime("%H:%M")

        if "uhrzeit" in normalized or "zeit" in normalized:
            return f"Es ist {time_text} Uhr. Heute ist {weekday}, der {date_text}."
        return f"Heute ist {weekday}, der {date_text}."

    def _format_todos(self):
        todos = [todo for todo in self.get_user_todos() if not todo.get("done")]
        if not todos:
            return "Du hast aktuell keine offenen To-dos gespeichert."
        lines = ["Deine offenen To-dos:"]
        for todo in todos:
            title = todo.get("title", "")
            date = todo.get("date", "")
            note = todo.get("note", "")
            line = f"- {title}"
            if date:
                line += f" am {date}"
            if note:
                line += f" ({note})"
            lines.append(line)
        return "\n".join(lines)

    def _format_appointments(self):
        appointments = self.get_user_appointments()
        if not appointments:
            return "Du hast aktuell keine Termine gespeichert."
        lines = ["Deine gespeicherten Termine:"]
        for appointment in appointments:
            title = appointment.get("title", "")
            date = appointment.get("date", "")
            note = appointment.get("note", "")
            line = f"- {date}: {title}"
            if note:
                line += f" ({note})"
            lines.append(line)
        return "\n".join(lines)

    def _format_alerts(self):
        alerts = [alert for alert in self.get_user_alerts() if not alert.get("fired")]
        if not alerts:
            return "Es sind keine Erinnerungen geplant."
        alerts.sort(key=lambda alert: self._parse_memory_date(alert.get("due", "")) or datetime.max)
        lines = ["Geplante Erinnerungen:"]
        for alert in alerts:
            lines.append(f"- {alert.get('due', '')}: {alert.get('text', '')}")
        return "\n".join(lines)

    def _format_status_overview(self, include_todos=True, include_appointments=True):
        lines = []
        if include_todos:
            todos = [todo for todo in self.get_user_todos() if not todo.get("done")]
            lines.append("Offene To-dos:")
            if todos:
                for todo in todos:
                    title = todo.get("title", "")
                    date = todo.get("date", "")
                    note = todo.get("note", "")
                    line = f"- {title}"
                    if date:
                        line += f" am {date}"
                    if note:
                        line += f" ({note})"
                    lines.append(line)
            else:
                lines.append("- Keine offenen To-dos.")

        if include_appointments:
            if lines:
                lines.append("")
            appointments = self.get_user_appointments()
            lines.append("Wichtige Termine:")
            if appointments:
                for appointment in appointments[-8:]:
                    title = appointment.get("title", "")
                    date = appointment.get("date", "")
                    note = appointment.get("note", "")
                    line = f"- {date}: {title}"
                    if note:
                        line += f" ({note})"
                    lines.append(line)
            else:
                lines.append("- Keine Termine gespeichert.")

        return "\n".join(lines)

    def _format_reminders(self):
        reminders = self.get_user_reminders()
        if not reminders:
            return "Du hast aktuell keine permanenten Erinnerungen gespeichert."
        lines = ["Deine permanenten Erinnerungen:"]
        for reminder in reminders:
            lines.append(f"- {reminder}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Tools (Function Calling)
    # ------------------------------------------------------------------

    def _tool_specs(self):
        return [
            {
                "name": "add_todo",
                "description": (
                    "Speichert ein To-do: eine Aufgabe, die ich erledigen muss, "
                    "z. B. 'Wäsche waschen' oder 'Bewerbung abschicken'. Nicht für "
                    "Ereignisse mit festem Zeitpunkt (dafür add_appointment) und nicht "
                    "für dauerhafte Fakten oder Präferenzen (dafür add_reminder)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Kurzer Titel des To-dos"},
                        "date": {"type": "string", "description": "Optionales Fälligkeitsdatum im Format TT.MM.JJJJ"},
                        "note": {"type": "string", "description": "Optionale Notiz"},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "complete_todo",
                "description": "Hakt ein offenes To-do als erledigt ab. Der Titel darf ein Teilstring sein.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Titel oder Teil des Titels"},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "delete_todo",
                "description": "Löscht ein To-do endgültig. Der Titel darf ein Teilstring sein.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Titel oder Teil des Titels"},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "add_appointment",
                "description": (
                    "Speichert einen Termin: ein Ereignis mit festem Zeitpunkt, zu dem "
                    "ich irgendwo sein muss oder das stattfindet, z. B. Arztbesuch, "
                    "Meeting, Klausur, Geburtstag, Konzert. Aktualisiert auch den "
                    "ICS-Kalender. Nicht für Aufgaben ohne festen Zeitpunkt (dafür "
                    "add_todo) und nicht für dauerhafte Fakten oder Präferenzen "
                    "(dafür add_reminder)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Titel des Termins"},
                        "date": {
                            "type": "string",
                            "description": (
                                "Datum im Format TT.MM.JJJJ HH:MM oder TT.MM.JJJJ. "
                                "Relative Angaben wie 'morgen' vorher anhand der "
                                "umgerechneten Datumsangaben im Prompt auflösen."
                            ),
                        },
                        "note": {"type": "string", "description": "Optionale Notiz"},
                    },
                    "required": ["title", "date"],
                },
            },
            {
                "name": "delete_appointment",
                "description": "Löscht einen Termin endgültig. Der Titel darf ein Teilstring sein.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Titel oder Teil des Titels"},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "add_reminder",
                "description": (
                    "Speichert eine dauerhafte Erinnerung, Präferenz oder einen Fakt "
                    "als Freitext, z. B. 'isst vegetarisch'. Nicht für Termine "
                    "mit festem Zeitpunkt (dafür add_appointment) und nicht für "
                    "erledigbare Aufgaben (dafür add_todo)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Text der Erinnerung"},
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "delete_reminder",
                "description": "Löscht eine dauerhafte Erinnerung. Der Text darf ein Teilstring sein.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Text oder Teil des Texts"},
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "schedule_reminder",
                "description": (
                    "Plant eine Erinnerung zu einem konkreten Zeitpunkt. Der "
                    "Hintergrunddienst meldet sich dann von selbst, z. B. bei "
                    "'Erinnere mich morgen um 9 Uhr ans Anrufen'. Nur nutzen, wenn "
                    "aktiv um eine Erinnerung gebeten wird — nicht beim bloßen "
                    "Speichern eines Termins."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Woran erinnert werden soll"},
                        "date": {
                            "type": "string",
                            "description": (
                                "Zeitpunkt im Format TT.MM.JJJJ HH:MM. Relative Angaben "
                                "anhand der umgerechneten Datumsangaben im Prompt auflösen."
                            ),
                        },
                    },
                    "required": ["text", "date"],
                },
            },
            {
                "name": "remind_before_appointment",
                "description": (
                    "Plant eine Erinnerung eine bestimmte Zeit vor einem bereits "
                    "gespeicherten Termin, z. B. 'Erinnere mich eine Stunde vor dem "
                    "Zahnarzttermin'. Der Zeitpunkt wird automatisch berechnet."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Titel oder Teil des Termintitels"},
                        "minutes_before": {
                            "type": "integer",
                            "description": "Vorlauf in Minuten, Standard 60",
                        },
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "list_scheduled_reminders",
                "description": "Listet alle geplanten, noch nicht ausgelösten Erinnerungen auf.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "cancel_scheduled_reminder",
                "description": "Sagt eine geplante Erinnerung ab. Der Text darf ein Teilstring sein.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Text oder Teil des Erinnerungstexts"},
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "list_todos",
                "description": "Listet alle offenen To-dos auf.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "list_appointments",
                "description": "Listet alle gespeicherten Termine auf.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "list_reminders",
                "description": "Listet alle dauerhaften Erinnerungen auf.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "save_user_info",
                "description": "Speichert eine Info über den Nutzer dauerhaft im Profil, z. B. Wohnort oder Studiengang.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "description": "Name der Info, z. B. 'Wohnort'"},
                        "value": {"type": "string", "description": "Wert der Info"},
                    },
                    "required": ["key", "value"],
                },
            },
        ]

    def _openai_tools(self):
        return [{"type": "function", **spec} for spec in self._tool_specs()]

    def _gemini_tools(self):
        return [
            self.tool_add_todo,
            self.tool_complete_todo,
            self.tool_delete_todo,
            self.tool_add_appointment,
            self.tool_delete_appointment,
            self.tool_add_reminder,
            self.tool_delete_reminder,
            self.tool_schedule_reminder,
            self.tool_remind_before_appointment,
            self.tool_list_scheduled_reminders,
            self.tool_cancel_scheduled_reminder,
            self.tool_list_todos,
            self.tool_list_appointments,
            self.tool_list_reminders,
            self.tool_save_user_info,
        ]

    def _execute_tool(self, name, args):
        log_status(f"Tool-Aufruf: {name} {args}")
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return f"Unbekanntes Tool: {name}"
        try:
            return handler(**args)
        except TypeError as exc:
            return f"Fehlerhafte Tool-Argumente: {exc}"
        except Exception as exc:
            return f"Tool-Fehler: {exc}"

    def _match_index(self, texts, query):
        normalized = query.strip().lower()
        if not normalized:
            return None, "Bitte gib einen Titel an."
        exact = [index for index, text in enumerate(texts) if text.lower() == normalized]
        if len(exact) == 1:
            return exact[0], None
        partial = [
            index
            for index, text in enumerate(texts)
            if normalized in text.lower() or text.lower() in normalized
        ]
        if not exact and len(partial) == 1:
            return partial[0], None
        candidates = exact or partial
        if not candidates:
            return None, f"Kein Eintrag gefunden für: {query}"
        options = "; ".join(texts[index] for index in candidates)
        return None, f"Mehrere Einträge passen zu '{query}': {options}. Bitte präzisieren."

    def tool_add_todo(self, title: str, date: str = "", note: str = "") -> str:
        """Speichert ein To-do: eine Aufgabe, die ich erledigen muss.

        Nicht für Ereignisse mit festem Zeitpunkt (add_appointment) und nicht
        für dauerhafte Fakten oder Präferenzen (add_reminder).
        Datum optional im Format TT.MM.JJJJ.
        """
        title = title.strip()
        if not title:
            return "Titel fehlt."
        self.add_user_todo(title, date.strip(), note.strip())
        suffix = f" am {date.strip()}" if date.strip() else ""
        return f"Ist notiert: {title}{suffix}."

    def tool_complete_todo(self, title: str) -> str:
        """Hakt ein offenes To-do als erledigt ab. Der Titel darf ein Teilstring sein."""
        todos = self.get_user_todos()
        open_indices = [index for index, todo in enumerate(todos) if not todo.get("done")]
        match, error = self._match_index(
            [todos[index].get("title", "") for index in open_indices], title
        )
        if error:
            return error
        real_index = open_indices[match]
        set_todo_done(self.memory, real_index, True)
        save_memory(self.memory_path, self.memory)
        return f"To-do erledigt: {todos[real_index].get('title', '')}"

    def tool_delete_todo(self, title: str) -> str:
        """Löscht ein To-do endgültig. Der Titel darf ein Teilstring sein."""
        todos = self.get_user_todos()
        match, error = self._match_index([todo.get("title", "") for todo in todos], title)
        if error:
            return error
        deleted = todos[match].get("title", "")
        delete_todo(self.memory, match)
        save_memory(self.memory_path, self.memory)
        return f"To-do gelöscht: {deleted}"

    def tool_add_appointment(self, title: str, date: str, note: str = "") -> str:
        """Speichert einen Termin: ein Ereignis mit festem Zeitpunkt (Arzt, Meeting, Klausur, Feier).

        Nicht für Aufgaben ohne festen Zeitpunkt (add_todo) und nicht für
        dauerhafte Fakten oder Präferenzen (add_reminder).
        Datum im Format TT.MM.JJJJ HH:MM oder TT.MM.JJJJ; relative Angaben wie
        'morgen' vorher anhand der umgerechneten Datumsangaben im Prompt auflösen.
        """
        title = title.strip()
        date = date.strip()
        if not title or not date:
            return "Titel und Datum sind erforderlich."
        if self._parse_memory_date(date) is None:
            return "Ungültiges Datum. Nutze das Format TT.MM.JJJJ oder TT.MM.JJJJ HH:MM."
        # Der ICS-Export läuft mit, der Pfad gehört aber nicht in eine Antwort,
        # die vorgelesen werden kann.
        self.add_user_appointment(title, date, note.strip())
        return f"Ist eingetragen: {title} am {date}."

    def tool_delete_appointment(self, title: str) -> str:
        """Löscht einen Termin endgültig. Der Titel darf ein Teilstring sein."""
        appointments = self.get_user_appointments()
        match, error = self._match_index(
            [
                f"{appointment.get('title', '')} {appointment.get('date', '')}".strip()
                for appointment in appointments
            ],
            title,
        )
        if error:
            return error
        deleted = appointments[match]
        delete_appointment(self.memory, match)
        save_memory(self.memory_path, self.memory)
        self.export_ics_calendar()
        return f"Termin gelöscht: {deleted.get('title', '')} am {deleted.get('date', '')}"

    def tool_add_reminder(self, text: str) -> str:
        """Speichert eine dauerhafte Erinnerung, Präferenz oder einen Fakt als Freitext.

        Nicht für Termine mit festem Zeitpunkt (add_appointment) und nicht für
        erledigbare Aufgaben (add_todo).
        """
        text = text.strip()
        if not text:
            return "Text fehlt."
        self.add_user_reminder(text)
        return f"Erinnerung gespeichert: {text}"

    def tool_delete_reminder(self, text: str) -> str:
        """Löscht eine dauerhafte Erinnerung. Der Text darf ein Teilstring sein."""
        reminders = self.get_user_reminders()
        match, error = self._match_index([str(reminder) for reminder in reminders], text)
        if error:
            return error
        deleted = reminders[match]
        delete_reminder(self.memory, match)
        save_memory(self.memory_path, self.memory)
        return f"Erinnerung gelöscht: {deleted}"

    def tool_schedule_reminder(self, text: str, date: str) -> str:
        """Plant eine Erinnerung zu einem konkreten Zeitpunkt (TT.MM.JJJJ HH:MM).

        Der Hintergrunddienst meldet sich dann von selbst. Nur nutzen, wenn
        aktiv um eine Erinnerung gebeten wird.
        """
        text = text.strip()
        date = date.strip()
        if not text or not date:
            return "Text und Zeitpunkt sind erforderlich."
        due = self._parse_memory_date(date)
        if due is None:
            return "Ungültiger Zeitpunkt. Nutze das Format TT.MM.JJJJ HH:MM."
        if due < datetime.now():
            return f"Der Zeitpunkt {due.strftime('%d.%m.%Y %H:%M')} liegt in der Vergangenheit."
        alert = self.add_user_alert(text, due.strftime("%d.%m.%Y %H:%M"))
        return f"Alles klar, ich melde mich am {alert['due']} wegen {alert['text']}."

    def tool_remind_before_appointment(self, title: str, minutes_before: int = 60) -> str:
        """Plant eine Erinnerung eine bestimmte Zeit vor einem gespeicherten Termin."""
        appointments = self.get_user_appointments()
        match, error = self._match_index(
            [appointment.get("title", "") for appointment in appointments], title
        )
        if error:
            return error
        appointment = appointments[match]
        start = self._parse_memory_date(appointment.get("date", ""))
        if start is None:
            return f"Der Termin '{appointment.get('title', '')}' hat kein auswertbares Datum."
        try:
            lead = max(0, int(minutes_before))
        except (TypeError, ValueError):
            lead = 60
        due = start - timedelta(minutes=lead)
        if due < datetime.now():
            return (
                f"Der Erinnerungszeitpunkt für '{appointment.get('title', '')}' "
                f"({due.strftime('%d.%m.%Y %H:%M')}) liegt schon in der Vergangenheit."
            )
        alert = self.add_user_alert(
            f"{appointment.get('title', 'Termin')} in {lead} Minuten",
            due.strftime("%d.%m.%Y %H:%M"),
            source="appointment",
        )
        return f"Alles klar, ich melde mich am {alert['due']} wegen {alert['text']}."

    def tool_list_scheduled_reminders(self) -> str:
        """Listet alle geplanten, noch nicht ausgelösten Erinnerungen auf."""
        return self._format_alerts()

    def tool_cancel_scheduled_reminder(self, text: str) -> str:
        """Sagt eine geplante Erinnerung ab. Der Text darf ein Teilstring sein."""
        with self.memory_lock:
            alerts = self.get_user_alerts()
            pending = [
                index for index, alert in enumerate(alerts) if not alert.get("fired")
            ]
            match, error = self._match_index(
                [f"{alerts[index].get('text', '')} {alerts[index].get('due', '')}" for index in pending],
                text,
            )
            if error:
                return error
            real_index = pending[match]
            cancelled = alerts[real_index]
            delete_alert(self.memory, real_index)
            save_memory(self.memory_path, self.memory)
        return f"Erinnerung abgesagt: {cancelled.get('text', '')} ({cancelled.get('due', '')})"

    def tool_list_todos(self) -> str:
        """Listet alle offenen To-dos auf."""
        return self._format_todos()

    def tool_list_appointments(self) -> str:
        """Listet alle gespeicherten Termine auf."""
        return self._format_appointments()

    def tool_list_reminders(self) -> str:
        """Listet alle dauerhaften Erinnerungen auf."""
        return self._format_reminders()

    def tool_save_user_info(self, key: str, value: str) -> str:
        """Speichert eine Info über den Nutzer dauerhaft im Profil."""
        key = key.strip()
        value = value.strip()
        if not key or not value:
            return "Name und Wert sind erforderlich."
        if key in ("appointments", "todos", "reminders", "history"):
            return "Dieser Name ist reserviert."
        self.set_user_info(key, value)
        return f"Gespeichert: {key} = {value}"

    def _generate_with_provider_fallback(self, prompt, route="balanced", use_tools=True):
        last_error = None
        for provider in self.provider_candidates:
            try:
                model = self._select_model_for_route(provider, route)
                if provider == "openai":
                    return self._generate_openai(prompt, route, model, use_tools)
                if provider == "gemini":
                    if self.mode == "new":
                        return self._generate_gemini_with_fallback(prompt, route, model, use_tools)
                    response = self.chat.send_message(prompt)
                    self.last_model_route = {"route": route, "provider": "gemini", "model": self.model}
                    return response.text
            except Exception as exc:
                last_error = exc
                log_status(f"Provider fehlgeschlagen ({provider}): {exc}")
        if last_error is not None:
            raise last_error
        raise RuntimeError("Kein API-Provider konfiguriert.")

    def _generate_openai(self, prompt, route="balanced", model=None, use_tools=True):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI-Paket fehlt. Installiere es mit: python3 -m pip install openai"
            ) from exc

        if self.openai_client is None:
            self.openai_client = OpenAI(
                api_key=self.openai_api_key,
                timeout=self.api_timeout_ms / 1000,
            )

        active_model = model or self.openai_model
        log_status(f"API-Anfrage an OpenAI gestartet: {active_model} ({route})")
        tools = self._openai_tools() if use_tools else []
        input_items = [{"role": "user", "content": prompt}]
        response = None
        for _ in range(MAX_TOOL_ROUNDS):
            response = self.openai_client.responses.create(
                model=active_model,
                instructions=self.system_instruction,
                input=input_items,
                tools=tools,
            )
            calls = [
                item for item in response.output
                if getattr(item, "type", "") == "function_call"
            ]
            if not calls:
                break
            input_items += response.output
            input_items += self._run_tool_calls(calls)
        self.last_model_route = {"route": route, "provider": "openai", "model": active_model}
        log_status(f"OpenAI-Modell aktiv: {active_model}")
        return response.output_text

    def _run_tool_calls(self, calls):
        outputs = []
        for call in calls:
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            result = self._execute_tool(call.name, args)
            outputs.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": str(result),
                }
            )
        return outputs

    def _stream_openai(self, prompt, route="balanced", use_tools=True):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI-Paket fehlt. Installiere es mit: python3 -m pip install openai"
            ) from exc

        if self.openai_client is None:
            self.openai_client = OpenAI(
                api_key=self.openai_api_key,
                timeout=self.api_timeout_ms / 1000,
            )

        active_model = self._select_model_for_route("openai", route)
        log_status(f"Streaming-Anfrage an OpenAI gestartet: {active_model} ({route})")
        tools = self._openai_tools() if use_tools else []
        input_items = [{"role": "user", "content": prompt}]
        for _ in range(MAX_TOOL_ROUNDS):
            with self.openai_client.responses.stream(
                model=active_model,
                instructions=self.system_instruction,
                input=input_items,
                tools=tools,
            ) as stream:
                for event in stream:
                    if event.type == "response.output_text.delta":
                        yield event.delta
                final = stream.get_final_response()
            calls = [
                item for item in final.output
                if getattr(item, "type", "") == "function_call"
            ]
            if not calls:
                break
            input_items += final.output
            input_items += self._run_tool_calls(calls)
        self.last_model_route = {"route": route, "provider": "openai", "model": active_model}
        log_status(f"OpenAI-Streaming-Modell aktiv: {active_model}")

    def _generate_gemini_with_fallback(self, prompt, route="balanced", preferred_model=None, use_tools=True):
        last_error = None
        model_candidates = [preferred_model] + self.model_candidates if preferred_model else self.model_candidates
        seen = set()
        model_candidates = [model for model in model_candidates if model and not (model in seen or seen.add(model))]
        for model in model_candidates:
            self.model = model
            try:
                log_status(f"Teste Gemini-Modell: {model} ({route})")
                response = self.client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        tools=self._gemini_tools() if use_tools else None,
                    ),
                )
                self.last_model_route = {"route": route, "provider": "gemini", "model": model}
                log_status(f"Gemini-Modell aktiv: {model}")
                return response.text
            except Exception as exc:
                last_error = exc
                error_text = str(exc)
                can_try_next_model = any(
                    marker in error_text
                    for marker in ("404", "NOT_FOUND", "503", "UNAVAILABLE")
                )
                if not can_try_next_model:
                    raise
                log_status(f"Gemini-Modell nicht verfügbar: {model}")
        raise last_error

    def set_user_info(self, key, value):
        set_pref(self.memory, key, value)
        save_memory(self.memory_path, self.memory)

    def add_user_appointment(self, title, date, note=""):
        add_appointment(self.memory, title, date, note)
        save_memory(self.memory_path, self.memory)
        return self.export_ics_calendar()

    def add_user_todo(self, title, date="", note=""):
        add_todo(self.memory, title, date, note)
        save_memory(self.memory_path, self.memory)

    def add_user_reminder(self, text):
        add_reminder(self.memory, text)
        save_memory(self.memory_path, self.memory)

    def get_user_info(self, key, default=""):
        return get_prefs(self.memory).get(key, default)

    def get_user_appointments(self):
        return get_appointments(self.memory)

    def get_user_todos(self):
        return get_todos(self.memory)

    def add_user_alert(self, text, due, source="manual"):
        with self.memory_lock:
            alert = add_alert(self.memory, text, due, source)
            save_memory(self.memory_path, self.memory)
        return alert

    def get_user_alerts(self):
        return get_alerts(self.memory)

    def get_due_alerts(self, now=None):
        """Liefert alle fälligen, noch nicht ausgelösten Erinnerungen."""
        now = now or datetime.now()
        due_alerts = []
        for alert in self.get_user_alerts():
            if alert.get("fired"):
                continue
            due = self._parse_memory_date(alert.get("due", ""))
            if due is not None and due <= now:
                due_alerts.append(alert)
        return due_alerts

    def mark_alert_done(self, alert_id):
        with self.memory_lock:
            changed = mark_alert_fired(self.memory, alert_id)
            if changed:
                save_memory(self.memory_path, self.memory)
        return changed

    def get_user_reminders(self):
        return get_reminders(self.memory)

    def export_ics_calendar(self):
        export_path = Path(self.memory_path).with_name("alice_calendar.ics")
        export_path.parent.mkdir(parents=True, exist_ok=True)
        export_path.write_text(self._build_ics_calendar(), encoding="utf-8")
        return str(export_path)

    def _applescript_escape(self, value):
        return str(value).replace("\\", "\\\\").replace('"', '\\"')

    def build_calendar_applescript(self, calendar_name="ALICE"):
        lines = [
            'tell application "Calendar"',
            f'  if not (exists calendar "{calendar_name}") then',
            f'    make new calendar with properties {{name:"{calendar_name}"}}',
            "  end if",
            f'  tell calendar "{calendar_name}"',
            "    delete every event",
        ]
        count = 0
        for appointment in self.get_user_appointments():
            raw_date = str(appointment.get("date", ""))
            start = self._parse_memory_date(raw_date)
            if start is None:
                continue
            count += 1
            title = self._applescript_escape(appointment.get("title", "Termin"))
            note = self._applescript_escape(appointment.get("note", ""))
            has_time = ":" in raw_date
            seconds = start.hour * 3600 + start.minute * 60 if has_time else 0
            lines.extend(
                [
                    "    set startDate to current date",
                    "    set day of startDate to 1",
                    f"    set year of startDate to {start.year}",
                    f"    set month of startDate to {start.month}",
                    f"    set day of startDate to {start.day}",
                    f"    set time of startDate to {seconds}",
                ]
            )
            properties = [
                f'summary:"{title}"',
                "start date:startDate",
                f"end date:startDate + {3600 if has_time else 86400}",
            ]
            if not has_time:
                properties.append("allday event:true")
            if note:
                properties.append(f'description:"{note}"')
            lines.append(
                "    make new event with properties {" + ", ".join(properties) + "}"
            )
        lines.extend(["  end tell", "end tell"])
        return "\n".join(lines), count

    def sync_to_macos_calendar(self, calendar_name="ALICE"):
        script, count = self.build_calendar_applescript(calendar_name)
        if count == 0:
            raise RuntimeError("Keine Termine mit gültigem Datum zum Exportieren.")
        if shutil.which("osascript") is None:
            raise RuntimeError("osascript ist nicht verfügbar (nur macOS).")
        log_status(f"Kalender-Sync gestartet: {count} Termine nach '{calendar_name}'.")
        result = subprocess.run(
            ["osascript", "-"],
            input=script,
            text=True,
            capture_output=True,
            timeout=60,
        )
        if result.returncode != 0:
            error = result.stderr.strip() or "AppleScript fehlgeschlagen."
            log_status(f"Kalender-Sync fehlgeschlagen: {error}")
            raise RuntimeError(error)
        log_status("Kalender-Sync abgeschlossen.")
        return count

    def speak(self, text):
        if not text:
            return None
        spoken_text = self._clean_spoken_text(text)
        if not spoken_text:
            return None
        if self.fish_api_key:
            try:
                return self._speak_with_fish(spoken_text)
            except Exception as exc:
                log_status(f"Fish.Audio Sprachausgabe fehlgeschlagen: {exc}")
        return self._speak_with_macos(spoken_text)

    @property
    def is_speaking(self):
        process = self.speech_process
        return process is not None and process.poll() is None

    def stop_speaking(self):
        """Bricht eine laufende Sprachausgabe sofort ab."""
        process = self.speech_process
        if process is None or process.poll() is not None:
            return False
        try:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            log_status("Sprachausgabe abgebrochen.")
            return True
        except Exception as exc:
            log_status(f"Abbrechen der Sprachausgabe fehlgeschlagen: {exc}")
            return False
        finally:
            self.speech_process = None

    def wait_for_speech(self, timeout=None):
        """Wartet, bis die Sprachausgabe durch ist (oder abgebrochen wurde)."""
        process = self.speech_process
        if process is None:
            return
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        except Exception:
            pass

    def _speak_with_fish(self, text):
        if shutil.which("afplay") is None:
            raise RuntimeError("afplay ist nicht verfügbar.")

        speech_dir = Path(self.memory_path).with_name("speech")
        speech_dir.mkdir(parents=True, exist_ok=True)
        audio_path = speech_dir / f"alice_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.mp3"

        payload = {
            "text": text,
            "format": "mp3",
            "mp3_bitrate": 128,
            "normalize": True,
        }
        if self.fish_voice_id:
            payload["reference_id"] = self.fish_voice_id

        request = urllib.request.Request(
            "https://api.fish.audio/v1/tts",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.fish_api_key}",
                "Content-Type": "application/json",
                "model": self.fish_model,
            },
            method="POST",
        )

        log_status("Fish.Audio TTS-Anfrage gestartet.")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                audio_path.write_bytes(response.read())
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code}: {error_body}") from exc

        log_status(f"Fish.Audio TTS-Audio gespeichert: {audio_path}")
        self.stop_speaking()
        self.speech_process = subprocess.Popen(["afplay", str(audio_path)])
        return self.speech_process

    def _speak_with_macos(self, text):
        if shutil.which("say") is None:
            return None
        command = ["say"]
        if self.voice:
            command.extend(["-v", self.voice])
        command.append(text)
        self.stop_speaking()
        self.speech_process = subprocess.Popen(command)
        return self.speech_process

    def _clean_spoken_text(self, text):
        """Bereitet Text für die Sprachausgabe auf.

        Erst Markdown, Links und Emoji entfernen, dann Datum, Uhrzeit und
        Zahlen in Worte umschreiben. Das Ergebnis geht nur an die Stimme —
        im Chat bleibt der geschriebene Text stehen.
        """
        text = re.sub(r"[*_`#>\[\]()]", "", text)
        text = re.sub(r"https?://\S+", "", text)
        text = re.sub(
            r"[\U0001F000-\U0001FAFF\U00002700-\U000027BF\U00002600-\U000026FF]",
            "",
            text,
        )
        text = re.sub(r"\s+", " ", text).strip()
        return to_spoken(text)

    def _stable_event_uid(self, appointment):
        fingerprint = "|".join(
            str(appointment.get(key, "")) for key in ("title", "date", "note")
        )
        digest = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]
        return f"alice-{digest}@alice"

    ICS_VTIMEZONE = [
        "BEGIN:VTIMEZONE",
        "TZID:Europe/Berlin",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:+0100",
        "TZOFFSETTO:+0200",
        "TZNAME:CEST",
        "DTSTART:19700329T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
        "END:DAYLIGHT",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:+0200",
        "TZOFFSETTO:+0100",
        "TZNAME:CET",
        "DTSTART:19701025T030000",
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]

    def _build_ics_calendar(self):
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        event_lines = []
        has_timed_event = False
        for appointment in self.get_user_appointments():
            start = self._parse_memory_date(appointment.get("date", ""))
            if start is None:
                continue
            has_time = ":" in str(appointment.get("date", ""))
            has_timed_event = has_timed_event or has_time
            event_lines.extend(
                self._build_ics_event(
                    uid=self._stable_event_uid(appointment),
                    title=appointment.get("title", ""),
                    description=appointment.get("note", ""),
                    start=start,
                    timestamp=now,
                    all_day=not has_time,
                )
            )
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//ALICE//Memory Calendar//DE",
            "CALSCALE:GREGORIAN",
        ]
        if has_timed_event:
            lines.extend(self.ICS_VTIMEZONE)
        lines.extend(event_lines)
        lines.append("END:VCALENDAR")
        return "\r\n".join(lines) + "\r\n"

    def _build_ics_event(self, uid, title, description, start, timestamp, all_day):
        lines = [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{timestamp}",
            f"SUMMARY:{self._ics_escape(title)}",
        ]
        if description:
            lines.append(f"DESCRIPTION:{self._ics_escape(description)}")
        if all_day:
            lines.append(f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}")
            lines.append(f"DTEND;VALUE=DATE:{(start + timedelta(days=1)).strftime('%Y%m%d')}")
        else:
            end = start + timedelta(hours=1)
            lines.append(f"DTSTART;TZID=Europe/Berlin:{start.strftime('%Y%m%dT%H%M%S')}")
            lines.append(f"DTEND;TZID=Europe/Berlin:{end.strftime('%Y%m%dT%H%M%S')}")
        lines.append("END:VEVENT")
        return lines

    def _parse_memory_date(self, value):
        value = str(value or "").strip().rstrip(".")
        formats = (
            "%d.%m.%Y %H:%M",
            "%d.%m.%Y",
            "%d.%m.%y %H:%M",
            "%d.%m.%y",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%d",
        )
        for date_format in formats:
            try:
                return datetime.strptime(value, date_format)
            except ValueError:
                continue
        # Datum ohne Jahr, z. B. "14.05" oder "14.05 09:30":
        # dieses Jahr annehmen, oder nächstes Jahr, wenn schon vorbei.
        for date_format in ("%d.%m %H:%M", "%d.%m"):
            try:
                # Gegen Schaltjahr 2000 parsen, damit auch der 29.02. klappt.
                parsed = datetime.strptime(f"2000 {value}", f"%Y {date_format}")
            except ValueError:
                continue
            now = datetime.now()
            try:
                candidate = parsed.replace(year=now.year)
                if candidate.date() < now.date():
                    candidate = candidate.replace(year=now.year + 1)
            except ValueError:  # 29.02. in einem Nicht-Schaltjahr
                candidate = parsed.replace(year=now.year + 1, day=28)
            return candidate
        return None

    def _ics_escape(self, value):
        return (
            str(value)
            .replace("\\", "\\\\")
            .replace(";", "\\;")
            .replace(",", "\\,")
            .replace("\n", "\\n")
        )

    def start_listening(self, on_text, on_error, language="de-DE"):
        log_status("Spracherkennung wird vorbereitet.")
        try:
            import speech_recognition as sr
        except ImportError as exc:
            log_status("SpeechRecognition oder PyAudio fehlt.")
            raise RuntimeError(
                "Spracherkennung fehlt. Installiere sie mit: "
                "python3 -m pip install SpeechRecognition PyAudio"
            ) from exc

        # Ältere Aufrufer erwarten nur den Text, neuere zusätzlich die Alternativen.
        try:
            wants_alternatives = len(inspect.signature(on_text).parameters) >= 2
        except (TypeError, ValueError):
            wants_alternatives = False

        # Eine zur Laufzeit gesetzte Wahl (Knopf in der Oberfläche) schlägt
        # die Umgebungsvariable.
        wanted = self.preferred_mic or os.getenv("ALICE_MIC_DEVICE", "").strip()
        device_index = self._resolve_microphone(sr, wanted)
        # Zielpegel der Normalisierung: das eingebaute MacBook-Mikrofon liefert
        # einkanalig ein sehr leises Rohsignal, mit dem die Spracherkennung
        # nichts anfangen kann. Wir heben es vor dem Erkennen an.
        target_peak = float(os.getenv("ALICE_MIC_TARGET_PEAK", "0.55"))
        max_gain = float(os.getenv("ALICE_MIC_MAX_GAIN", "500"))

        recognizer = sr.Recognizer()
        # Länger kalibrieren und einen Sicherheitsaufschlag auf die Schwelle:
        # sonst löst jedes Hintergrundgeräusch eine nutzlose Google-Anfrage aus.
        calibration = float(os.getenv("ALICE_MIC_CALIBRATION", "2.0"))
        # Die Schwelle richtet sich nach dem gemessenen Ruhepegel, nicht nach
        # einem festen Wert: bei leisem Mikrofon wäre der viel zu hoch und die
        # Stimme löst nie aus, bei lautem viel zu niedrig. Der feste Wert lässt
        # sich mit ALICE_MIC_MIN_THRESHOLD überschreiben (alice_mic_check.py
        # misst den passenden).
        threshold_factor = float(os.getenv("ALICE_MIC_THRESHOLD_FACTOR", "3.0"))
        floor = float(os.getenv("ALICE_MIC_FLOOR", "35"))
        fixed_threshold = os.getenv("ALICE_MIC_MIN_THRESHOLD", "").strip()
        try:
            log_status("Mikrofon wird geöffnet.")
            microphone = sr.Microphone(device_index=device_index)
            with microphone as source:
                log_status(f"Umgebungsgeräusche werden kalibriert ({calibration:.1f}s).")
                recognizer.adjust_for_ambient_noise(source, duration=calibration)
            measured = recognizer.energy_threshold
            if fixed_threshold:
                recognizer.energy_threshold = float(fixed_threshold)
            else:
                recognizer.energy_threshold = max(measured * threshold_factor, floor)
            # Aus: die dynamische Nachregelung zieht die Schwelle in einem leisen
            # Raum wieder auf fast null und jedes Rascheln löst eine Aufnahme aus.
            recognizer.dynamic_energy_threshold = False
            # Denkpausen mitten im Satz nicht als Satzende werten.
            recognizer.pause_threshold = float(os.getenv("ALICE_MIC_PAUSE", "1.1"))
            log_status(
                f"Mikrofon ist bereit (gemessen {measured:.0f}, "
                f"Schwelle {recognizer.energy_threshold:.0f})."
            )
            self._warn_if_microphone_is_quiet(sr, measured, device_index)
        except AttributeError as exc:
            # SpeechRecognition meldet fehlendes PyAudio als AttributeError.
            log_status(f"PyAudio fehlt: {exc}")
            raise RuntimeError(
                "PyAudio fehlt, deshalb gibt es keinen Mikrofonzugriff. "
                "Installiere es mit: brew install portaudio && "
                "python3 -m pip install PyAudio"
            ) from exc
        except OSError as exc:
            log_status(f"Mikrofon konnte nicht geöffnet werden: {exc}")
            raise RuntimeError(
                "Ich kann nicht auf das Mikrofon zugreifen. Prüfe die "
                "Mikrofonberechtigung in den Systemeinstellungen."
            ) from exc

        def amplify(audio):
            """Hebt eine leise Aufnahme auf einen brauchbaren Pegel an."""
            raw = audio.get_raw_data()
            width = audio.sample_width
            peak = audioop.max(raw, width)
            if peak <= 0:
                return audio, 1.0, 0
            factor = min((target_peak * 32767.0) / peak, max_gain)
            if factor <= 1.2:
                return audio, 1.0, peak
            return (
                sr.AudioData(audioop.mul(raw, width, factor), audio.sample_rate, width),
                factor,
                peak,
            )

        def callback(_, audio):
            log_status("Audiosegment empfangen.")
            previous_timeout = socket.getdefaulttimeout()
            alternatives = []
            audio, gain, peak = amplify(audio)
            if gain > 1.2:
                log_status(f"Aufnahme verstärkt: Spitze {peak} x{gain:.0f}")
            try:
                log_status("Spracherkennung startet.")
                socket.setdefaulttimeout(12)
                # show_all liefert auch die Zweit- und Drittvorschläge. Das deutsche
                # Modell hört "Alice" gern als "alles" - in den Alternativen steht
                # der Name oft trotzdem drin.
                result = recognizer.recognize_google(audio, language=language, show_all=True)
                if not result or not result.get("alternative"):
                    raise sr.UnknownValueError()
                alternatives = [
                    entry["transcript"]
                    for entry in result["alternative"]
                    if entry.get("transcript")
                ]
                if not alternatives:
                    raise sr.UnknownValueError()
                text = alternatives[0]
            except sr.UnknownValueError:
                log_status("Spracherkennung konnte keinen Text erkennen.")
                on_error("Ich konnte das Gesprochene nicht verstehen.")
                return
            except sr.RequestError as exc:
                log_status(f"Spracherkennungsdienst nicht erreichbar: {exc}")
                on_error("Die Spracherkennung ist gerade nicht erreichbar.")
                return
            except (OSError, TimeoutError) as exc:
                log_status(f"Spracherkennung abgebrochen oder Zeitlimit erreicht: {exc}")
                on_error("Die Spracherkennung hat zu lange gedauert. Bitte erneut versuchen.")
                return
            finally:
                socket.setdefaulttimeout(previous_timeout)
            if len(alternatives) > 1:
                log_status(f"Spracherkennung erfolgreich: {text} | Alternativen: {alternatives[1:]}")
            else:
                log_status(f"Spracherkennung erfolgreich: {text}")
            if wants_alternatives:
                on_text(text, alternatives)
            else:
                on_text(text)

        self.stop_listening_callback = recognizer.listen_in_background(
            microphone,
            callback,
            # 8 Sekunden schnitten längere Sätze mittendrin ab.
            phrase_time_limit=float(os.getenv("ALICE_MIC_PHRASE_LIMIT", "15")),
        )
        log_status("Hintergrundaufnahme gestartet.")

    def list_microphones(self):
        """Alle Eingabegeräte als (Index, Name). Leer, wenn PyAudio fehlt."""
        try:
            import speech_recognition as sr
        except ImportError:
            return []
        try:
            return list(enumerate(sr.Microphone.list_microphone_names()))
        except Exception as exc:
            log_status(f"Geräteliste nicht lesbar: {exc}")
            return []

    def find_microphone(self, hints):
        """Erstes Eingabegerät, dessen Name einen der Hinweise enthält."""
        for index, name in self.list_microphones():
            lowered = name.lower()
            if any(hint in lowered for hint in hints):
                return index, name
        return None

    def probe_microphone(self, device_index, seconds=1.2):
        """Misst den Pegel eines Geräts.

        Ein Gerät kann gelistet sein und trotzdem nichts liefern — beim iPhone
        ist genau das der Fall, wenn Continuity gerade nicht aktiv ist. Deshalb
        wird gemessen statt nur nachgesehen, ob es existiert.
        """
        import speech_recognition as sr

        levels = []
        with sr.Microphone(device_index=device_index) as source:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                chunk = source.stream.read(1024)
                if not chunk:
                    break
                levels.append(audioop.rms(chunk, source.SAMPLE_WIDTH))
        return sum(levels) / len(levels) if levels else 0.0

    def auto_select_microphone(self, seconds=1.0, minimum=15):
        """Misst alle Eingänge durch und nimmt den lautesten brauchbaren.

        Ersetzt jede manuelle Gerätewahl: Ist das Handy per Continuity da,
        gewinnt es von selbst (gemessen 220 gegenüber 4 beim eingebauten
        Mikrofon). Ist es weg, fällt ALICE auf das nächstbeste zurück und sagt
        im Protokoll, was sie nimmt.

        Gibt ``(index, name, pegel)`` zurück, oder ``None`` wenn kein Gerät
        ein verwertbares Signal liefert.
        """
        gemessen = []
        for index, name in self.list_microphones():
            try:
                level = self.probe_microphone(index, seconds=seconds)
            except Exception as exc:
                log_status(f"  [{index}] {name}: nicht nutzbar ({type(exc).__name__})")
                continue
            gemessen.append((level, index, name))
            log_status(f"  [{index}] {name}: Pegel {level:.0f}")

        brauchbar = [eintrag for eintrag in gemessen if eintrag[0] >= minimum]
        if not brauchbar:
            log_status("Kein Eingang liefert ein verwertbares Signal.")
            return None
        level, index, name = max(brauchbar)
        self.preferred_mic = index
        self.active_mic_name = name
        self.mic_noise_level = level
        log_status(f"Mikrofon gewählt: [{index}] {name} (Pegel {level:.0f})")
        return index, name, level

    def _resolve_microphone(self, sr, wanted):
        """Wählt das Eingabegerät: Index, Namensteil oder Systemstandard."""
        if not wanted:
            self.active_mic_name = "Systemstandard"
            return None
        wanted = str(wanted)
        try:
            names = sr.Microphone.list_microphone_names()
        except Exception as exc:
            log_status(f"Geräteliste nicht lesbar: {exc}")
            self.active_mic_name = "Systemstandard"
            return None
        if wanted.isdigit():
            index = int(wanted)
            self.active_mic_name = names[index] if index < len(names) else f"Gerät {index}"
            log_status(f"Mikrofon gewählt: [{index}] {self.active_mic_name}")
            return index
        for index, name in enumerate(names):
            if wanted.lower() in name.lower():
                self.active_mic_name = name
                log_status(f"Mikrofon gewählt: [{index}] {name}")
                return index
        log_status(f"Kein Mikrofon passt zu '{wanted}', nutze den Systemstandard.")
        self.active_mic_name = "Systemstandard"
        return None

    def _warn_if_microphone_is_quiet(self, sr, measured, device_index):
        """Ein fast totes Eingabegerät ist die häufigste Ursache für Nichterkennung."""
        if measured >= 15:
            return
        try:
            names = sr.Microphone.list_microphone_names()
            current = names[device_index] if device_index is not None else "Systemstandard"
        except Exception:
            names, current = [], "Systemstandard"
        log_status(
            f"WARNUNG: '{current}' liefert fast kein Signal (Ruhepegel {measured:.0f}). "
            "Die Spracherkennung wird damit kaum etwas verstehen."
        )
        if names:
            options = ", ".join(f"[{i}] {n}" for i, n in enumerate(names))
            log_status(f"Verfügbare Eingänge: {options}")
            log_status("Anderes Gerät wählen mit: export ALICE_MIC_DEVICE=\"<Index oder Name>\"")

    def stop_listening(self):
        if self.stop_listening_callback is None:
            log_status("Keine aktive Hintergrundaufnahme zum Stoppen.")
            return
        log_status("Hintergrundaufnahme wird gestoppt.")
        self.stop_listening_callback(wait_for_stop=False)
        self.stop_listening_callback = None
        log_status("Hintergrundaufnahme gestoppt.")
