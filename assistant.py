"""Hintergrunddienst für ALICE.

Zwei Bausteine, die unabhängig voneinander an- und ausgeschaltet werden können:

* ``ReminderScheduler`` prüft im Hintergrund, ob eine geplante Erinnerung
  fällig ist, und meldet sich dann von selbst.
* ``VoiceLoop`` (in voice.py) hört lokal auf das Weckwort und beantwortet,
  was danach kommt.

``Assistant`` fasst beide zusammen und ist das, was Web-App und CLI steuern.
"""

import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from brain import log_status
from voice import VoiceLoop, DEFAULT_WAKE_MODEL

# Wie oft der Erinnerungsdienst nachsieht, ob etwas fällig ist.
REMINDER_POLL_SECONDS = 20
# Ab diesem Ruhepegel gilt ein Mikrofon als brauchbar.
MIN_USABLE_LEVEL = 15


class Notifier:
    """Stellt Erinnerungen zu: als macOS-Mitteilung, per Stimme und optional aufs Handy."""

    def __init__(self, brain, ntfy_topic="", speak=True, desktop=True):
        self.brain = brain
        self.ntfy_topic = (ntfy_topic or "").strip()
        self.speak = speak
        self.desktop = desktop

    def notify(self, title, message):
        delivered = []
        if self.desktop and self._notify_desktop(title, message):
            delivered.append("Mitteilung")
        if self.ntfy_topic and self._notify_ntfy(title, message):
            delivered.append("Push")
        if self.speak and self._notify_voice(message):
            delivered.append("Stimme")
        return delivered

    def _notify_desktop(self, title, message):
        if shutil.which("osascript") is None:
            return False
        # Über Umgebungsvariablen übergeben, damit Anführungszeichen im Text
        # das AppleScript nicht zerlegen können.
        script = (
            'display notification (system attribute "ALICE_MSG") '
            'with title (system attribute "ALICE_TITLE") sound name "Glass"'
        )
        try:
            environment = dict(os.environ, ALICE_MSG=message, ALICE_TITLE=title)
            subprocess.run(
                ["osascript", "-e", script],
                env=environment,
                capture_output=True,
                timeout=10,
                check=False,
            )
            return True
        except Exception as exc:
            log_status(f"Mitteilung fehlgeschlagen: {exc}")
            return False

    def _notify_ntfy(self, title, message):
        request = urllib.request.Request(
            f"https://ntfy.sh/{self.ntfy_topic}",
            data=message.encode("utf-8"),
            headers={"Title": title.encode("ascii", "replace").decode(), "Priority": "default"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10):
                return True
        except Exception as exc:
            log_status(f"Push fehlgeschlagen: {exc}")
            return False

    def _notify_voice(self, message):
        try:
            self.brain.speak(message)
            return True
        except Exception as exc:
            log_status(f"Sprachausgabe fehlgeschlagen: {exc}")
            return False


class ReminderScheduler:
    """Löst fällige Erinnerungen aus — genau einmal pro Erinnerung."""

    def __init__(self, brain, notifier, poll_seconds=REMINDER_POLL_SECONDS):
        self.brain = brain
        self.notifier = notifier
        self.poll_seconds = poll_seconds
        self._thread = None
        self._stop = threading.Event()
        self.last_check = None
        self.fired_count = 0

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="alice-reminders", daemon=True)
        self._thread.start()
        log_status("Erinnerungsdienst gestartet.")
        return True

    def stop(self):
        if not self.running:
            return False
        self._stop.set()
        self._thread.join(timeout=5)
        self._thread = None
        log_status("Erinnerungsdienst gestoppt.")
        return True

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception as exc:
                log_status(f"Erinnerungsdienst-Fehler: {exc}")
            self._stop.wait(self.poll_seconds)

    def check_once(self):
        """Prüft einmal auf Fälliges. Auch direkt aufrufbar, etwa im Test."""
        self.last_check = datetime.now()
        fired = []
        for alert in self.brain.get_due_alerts():
            # Erst als erledigt markieren, dann zustellen: lieber eine
            # Erinnerung verpassen als sie in einer Schleife wiederholen.
            if not self.brain.mark_alert_done(alert.get("id")):
                continue
            text = alert.get("text", "Erinnerung")
            log_status(f"Erinnerung fällig: {text}")
            self.notifier.notify("ALICE erinnert dich", text)
            self.fired_count += 1
            fired.append(alert)
        return fired


class Assistant:
    """Bündelt Erinnerungsdienst und Sprachsteuerung hinter einem Schalter."""

    def __init__(self, brain, ntfy_topic="", wake_model=DEFAULT_WAKE_MODEL, speak_reminders=True):
        self.brain = brain
        self.notifier = Notifier(brain, ntfy_topic=ntfy_topic, speak=speak_reminders)
        self.reminders = ReminderScheduler(brain, self.notifier)
        self.voice = VoiceLoop(brain, wake_model=wake_model)
        self.voice_error = ""

    def start_reminders(self):
        return self.reminders.start()

    def stop_reminders(self):
        return self.reminders.stop()

    def start_voice(self):
        """Wählt zuerst ein brauchbares Mikrofon, dann startet die Schleife."""
        try:
            log_status("Eingänge werden durchgemessen...")
            gewählt = self.brain.auto_select_microphone(minimum=MIN_USABLE_LEVEL)
            if gewählt is None:
                raise RuntimeError(
                    "Kein Mikrofon liefert ein verwertbares Signal. Prüfe die "
                    "Eingangslautstärke oder schließe ein Mikrofon an."
                )
            started = self.voice.start()
            self.voice_error = ""
            return started
        except Exception as exc:
            self.voice_error = str(exc)
            log_status(f"Sprachsteuerung nicht verfügbar: {exc}")
            raise

    def stop_voice(self):
        return self.voice.stop()

    def stop_all(self):
        self.stop_voice()
        self.stop_reminders()

    def next_alert(self):
        """Die zeitlich nächste offene Erinnerung, nach echtem Datum sortiert."""
        upcoming = []
        for alert in self.brain.get_user_alerts():
            if alert.get("fired"):
                continue
            due = self.brain._parse_memory_date(alert.get("due", ""))
            if due is not None:
                upcoming.append((due, alert))
        if not upcoming:
            return None
        return min(upcoming, key=lambda item: item[0])[1]

    def status(self):
        pending = [alert for alert in self.brain.get_user_alerts() if not alert.get("fired")]
        next_alert = self.next_alert()
        return {
            "reminders_running": self.reminders.running,
            "reminders_fired": self.reminders.fired_count,
            "reminders_last_check": (
                self.reminders.last_check.isoformat(timespec="seconds")
                if self.reminders.last_check
                else None
            ),
            "pending_alerts": len(pending),
            "next_alert": next_alert.get("due") if next_alert else None,
            "next_alert_text": next_alert.get("text") if next_alert else None,
            "voice_running": self.voice.running,
            "voice_wake_model": self.voice.wake_model,
            "microphone": self.brain.active_mic_name or "noch nicht gewählt",
            "mic_level": round(self.brain.mic_noise_level or 0),
            "voice_exchanges": self.voice.exchange_count,
            "voice_wakes": self.voice.wake_count,
            "voice_speaking": self.brain.is_speaking,
            "voice_last_heard": self.voice.last_heard,
            "voice_error": self.voice_error or self.voice.last_error,
            "push_enabled": bool(self.notifier.ntfy_topic),
        }
