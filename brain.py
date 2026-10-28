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

from database import (
    add_alert,
    add_appointment,
    append_message,
    delete_alert,
    delete_appointment,
    get_alerts,
    get_appointments,
    get_prefs,
    load_memory,
    mark_alert_fired,
    save_memory,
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

# Jede Tool-Runde ist ein kompletter API-Call: niedrig halten, damit die
# Antwort nicht durch mehrere Roundtrips verzögert wird.
MAX_TOOL_ROUNDS = 3


class AliceBrain:
    def __init__(
        self,
        openai_api_key=None,
        openai_model=None,
        memory_path=None,
        max_history=8,
        max_appointments=20,
        api_timeout_ms=30000,
        **_ignoriert,
    ):
        self.memory_path = memory_path or os.path.join(os.getcwd(), "memory", "alice.json")
        self.max_history = max_history
        self.max_appointments = max_appointments
        self.api_timeout_ms = api_timeout_ms
        self.memory = load_memory(self.memory_path)
        # Der Erinnerungsdienst schreibt aus einem eigenen Thread ins Memory,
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
        self.openai_api_key = openai_api_key
        self.openai_model = openai_model or "gpt-5.4-nano"
        self.openai_client = None
        self.last_model_route = {"provider": "local", "model": "local"}

    def _build_system_instruction(self):
        """Setzt den System-Prompt zusammen.

        Der Text bleibt frei von persönlichen Angaben: Der Name kommt aus dem
        Profil (``prefs.name``) oder ``ALICE_USER_NAME``, zusätzliche
        Charakterzüge aus ``ALICE_PERSONA``.
        """
        parts = [
            "Du bist ALICE, meine persönliche Terminassistentin. Du verwaltest "
            "meine Termine und erinnerst mich daran. Dein Ton ist freundlich, "
            "präzise und knapp. Du sprichst mich mit 'Du' an und antwortest auf "
            "Deutsch. Wenn du etwas nicht weißt, gib das offen zu."
        ]
        if self.user_name:
            parts.append(f"Du nennst mich {self.user_name}.")
        parts.append(
            "Du hast Tools, um Termine anzulegen, aufzulisten und zu löschen. Nutze "
            "sie, sobald ich einen Termin nenne. Frage nur nach, wenn Titel oder "
            "Zeitpunkt fehlen. Bitte ich dich aktiv darum, mich zu erinnern "
            "('Erinnere mich eine Stunde vorher'), planst du das mit "
            "remind_before_appointment; für einen freien Zeitpunkt nimmst du "
            "schedule_reminder. Ein Termin allein löst noch keine Erinnerung aus. "
            "Datumsangaben übergibst du den Tools im Format TT.MM.JJJJ HH:MM. "
            "Relative Angaben wie 'morgen' stehen bereits umgerechnet im Prompt; "
            "übernimm diese Werte exakt und rechne nicht selbst. Bestätige kurz, "
            "was du eingetragen hast, und erfinde keine Termine."
        )
        if self.persona:
            parts.append(self.persona)
        return " ".join(parts)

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

    def _extract_query_terms(self, text):
        stopwords = {
            "ich", "du", "mir", "mich", "mein", "meine", "meinen", "der", "die", "das", "den", "dem",
            "ein", "eine", "einen", "und", "oder", "aber", "bitte", "kannst", "kann", "alice", "hallo",
            "was", "wie", "wann", "wo", "warum", "welche", "welcher", "welches", "zeige", "gib",
            "termin", "termine", "erinnerung", "erinnerungen",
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
        """Wählt die Termine und Profilangaben aus, die zur Frage passen."""
        query_terms = self._extract_query_terms(user_input)
        prefs = get_prefs(self.memory)
        profile = [
            (key, value)
            for key, value in prefs.items()
            if key not in ("appointments", "todos", "reminders", "alerts")
            and isinstance(value, (str, int, float))
        ]
        appointments = get_appointments(self.memory)

        if not query_terms:
            return {"profile": profile[:6], "appointments": appointments[-self.max_appointments:]}

        def bewertet(eintrag):
            text = f"{eintrag.get('title', '')} {eintrag.get('date', '')} {eintrag.get('note', '')}"
            return self._memory_score(text, query_terms)

        passend = [a for a in appointments if bewertet(a) > 0]
        # Ohne Treffer lieber die jüngsten zeigen als gar nichts.
        return {
            "profile": profile[:6],
            "appointments": (passend or appointments)[-self.max_appointments:],
        }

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
        log_status(f"Prompt fertig ({len(prompt)} Zeichen).")
        log_status("API-Anfrage gestartet.")
        try:
            reply = self._generate_openai(prompt)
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
        chunks = []
        for chunk in self._stream_openai(prompt):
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
        """Beantwortet reine Datums- und Uhrzeitfragen ohne API-Aufruf."""
        normalized = user_input.lower()
        if re.search(r"\b(?:termine?|kalender)\b", normalized):
            return None
        if not re.search(r"\b(?:datum|wochentag|uhrzeit)\b|wie spät", normalized):
            return None
        now = datetime.now().astimezone()
        weekday = WEEKDAYS_DE[now.weekday()]
        if "uhrzeit" in normalized or "zeit" in normalized:
            return f"Es ist {now.strftime('%H:%M')} Uhr. Heute ist {weekday}, der {now.strftime('%d.%m.%Y')}."
        return f"Heute ist {weekday}, der {now.strftime('%d.%m.%Y')}."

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

    def _tool_specs(self):
        """Die Werkzeuge, mit denen das Modell Termine verwaltet."""
        return [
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
                "name": "list_appointments",
                "description": "Listet alle gespeicherten Termine auf.",
                "parameters": {"type": "object", "properties": {}},
            },
        ]

    def _openai_tools(self):
        return [{"type": "function", **spec} for spec in self._tool_specs()]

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

    def tool_list_appointments(self) -> str:
        """Listet alle gespeicherten Termine auf."""
        return self._format_appointments()

    def _openai(self):
        """Liefert den OpenAI-Client und baut ihn beim ersten Mal auf.

        Die Verbindung wird auf IPv4 festgelegt: Ist IPv6 im Netz defekt —
        wie hier gemessen — versucht Python es trotzdem zuerst und wartet
        rund 60 Sekunden in die Zeitüberschreitung, bevor es zurückfällt.
        """
        if self.openai_client is not None:
            return self.openai_client
        from openai import OpenAI

        kwargs = {"api_key": self.openai_api_key, "timeout": self.api_timeout_ms / 1000}
        try:
            import httpx

            kwargs["http_client"] = httpx.Client(
                transport=httpx.HTTPTransport(local_address="0.0.0.0"),
                timeout=self.api_timeout_ms / 1000,
            )
        except Exception as exc:
            log_status(f"IPv4-Bindung nicht möglich, nutze Standard: {exc}")
        self.openai_client = OpenAI(**kwargs)
        return self.openai_client

    def warm_up(self):
        """Baut die Verbindung zu OpenAI auf, bevor die erste Frage kommt."""
        if not self.openai_api_key:
            return False
        try:
            # Gleiche Form wie eine echte Anfrage, inklusive Tools.
            self._openai().responses.create(
                model=self.openai_model,
                instructions=self.system_instruction,
                input=[{"role": "user", "content": "Bereit?"}],
                tools=self._openai_tools(),
            )
            log_status("Verbindung zu OpenAI steht.")
            return True
        except Exception as exc:
            log_status(f"Vorwärmen fehlgeschlagen: {exc}")
            return False

    def _generate_openai(self, prompt):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI-Paket fehlt. Installiere es mit: python3 -m pip install openai"
            ) from exc

        active_model = self.openai_model
        log_status(f"API-Anfrage an OpenAI: {active_model}")
        tools = self._openai_tools()
        input_items = [{"role": "user", "content": prompt}]
        response = None
        for _ in range(MAX_TOOL_ROUNDS):
            response = self._openai().responses.create(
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
        self.last_model_route = {"provider": "openai", "model": active_model}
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

    def _stream_openai(self, prompt):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI-Paket fehlt. Installiere es mit: python3 -m pip install openai"
            ) from exc

        active_model = self.openai_model
        log_status(f"Streaming-Anfrage an OpenAI: {active_model}")
        tools = self._openai_tools()
        input_items = [{"role": "user", "content": prompt}]
        for _ in range(MAX_TOOL_ROUNDS):
            with self._openai().responses.stream(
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
        self.last_model_route = {"provider": "openai", "model": active_model}
        log_status(f"OpenAI-Streaming-Modell aktiv: {active_model}")

    def add_user_appointment(self, title, date, note=""):
        add_appointment(self.memory, title, date, note)
        save_memory(self.memory_path, self.memory)
        return self.export_ics_calendar()

    def get_user_info(self, key, default=""):
        return get_prefs(self.memory).get(key, default)

    def get_user_appointments(self):
        return get_appointments(self.memory)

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

