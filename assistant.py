"""Hintergrunddienst für ALICE.

Zwei Bausteine, die unabhängig voneinander an- und ausgeschaltet werden können:

* ``ReminderScheduler`` prüft im Hintergrund, ob eine geplante Erinnerung
  fällig ist, und meldet sich dann von selbst.
* ``VoiceListener`` hört auf das Weckwort und beantwortet, was danach kommt.

``Assistant`` fasst beide zusammen und ist das, was Web-App und CLI steuern.
"""

import difflib
import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from brain import log_status


DEFAULT_WAKE_WORD = "alice"
# Wie lange nach einer Antwort ohne erneutes Weckwort weitergesprochen werden darf.
FOLLOW_UP_SECONDS = 15
REMINDER_POLL_SECONDS = 20

# Googles deutsches Modell hört "Alice" zuverlässig als gängige deutsche Wörter.
# Diese Varianten stammen aus echten Transkripten im Protokoll.
WAKE_WORD_VARIANTS = {
    "alice": {
        "alice", "alles", "alis", "ellis", "elise", "alexis", "ali", "elis",
        # Aus echten Transkripten: "helles steht heute was an"
        "helles", "heless", "hellus", "helle's", "hallo's", "alois", "elias",
    },
    "computer": {"computer", "komputer", "computa", "kompjuter", "kombuter"},
}
# Ab dieser Ähnlichkeit gilt ein Wort als Weckwort (0..1).
WAKE_WORD_SIMILARITY = 0.72
# Nur die ersten Wörter einer Äußerung werden auf das Weckwort geprüft.
WAKE_WORD_SEARCH_TOKENS = 2
_WAKE_STRIP = " ,.?!:;-„“\"'"

# Abbruchkommandos. Werden geprüft, bevor irgendetwas anderes passiert - auch
# während ALICE gerade spricht oder eine Antwort erzeugt. Ohne Weckwort, denn
# wer unterbrechen will, ruft nicht erst höflich den Namen.
STOP_WORDS = {
    "stop", "stopp", "halt", "still", "ruhe", "schweig", "abbrechen", "abbruch",
    "aufhören", "aufhoeren", "genug", "danke",
}
STOP_PHRASES = (
    "sei still", "sei ruhig", "hör auf", "hoer auf", "halt die klappe",
    "nicht weiter", "lass gut sein",
)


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


class VoiceListener:
    """Hört auf das Weckwort und beantwortet die Frage danach."""

    def __init__(self, brain, wake_word=DEFAULT_WAKE_WORD, on_exchange=None, variants=None):
        self.brain = brain
        self.wake_word = (wake_word or DEFAULT_WAKE_WORD).lower()
        self.variants = self._build_variants(variants)
        self.on_exchange = on_exchange
        self._active = False
        self._busy = threading.Lock()
        self._cancelled = threading.Event()
        self._follow_up_until = None
        self.last_error = ""
        self.last_heard = ""
        self.exchange_count = 0
        self.stop_count = 0

    @property
    def running(self):
        return self._active

    def start(self):
        if self._active:
            return False
        self.brain.start_listening(self._on_text, self._on_error)
        self._active = True
        log_status(f"Sprachsteuerung aktiv (Weckwort: '{self.wake_word}').")
        return True

    def stop(self):
        if not self._active:
            return False
        self.brain.stop_listening()
        self._active = False
        self._follow_up_until = None
        log_status("Sprachsteuerung gestoppt.")
        return True

    def _on_error(self, message):
        # Im Dauerbetrieb ist "nichts verstanden" der Normalfall, kein Fehler.
        self.last_error = message

    def _in_follow_up(self):
        return self._follow_up_until is not None and datetime.now() < self._follow_up_until

    def _build_variants(self, extra=None):
        variants = {self.wake_word}
        variants |= WAKE_WORD_VARIANTS.get(self.wake_word, set())
        env_variants = os.getenv("ALICE_WAKE_VARIANTS", "")
        for source in (extra or [], env_variants.split(",")):
            for word in source:
                word = str(word).strip().lower()
                if word:
                    variants.add(word)
        return variants

    def is_wake_word(self, token):
        """Erkennt das Weckwort auch in verhörter Form."""
        token = token.strip(_WAKE_STRIP).lower()
        if not token:
            return False
        if token in self.variants:
            return True
        # Fuzzy-Vergleich fängt Verhörer ab, die nicht in der Liste stehen.
        return difflib.SequenceMatcher(None, token, self.wake_word).ratio() >= WAKE_WORD_SIMILARITY

    def _extract_from_one(self, text):
        """Sucht das Weckwort am Anfang und gibt den Rest zurück, sonst None."""
        tokens = " ".join(text.lower().split()).split()
        if not tokens:
            return None
        # Nur vorne suchen: "alles klar" mitten im Satz soll nicht auslösen,
        # "Hey Alice, ..." aber schon.
        for index in range(min(WAKE_WORD_SEARCH_TOKENS, len(tokens))):
            if self.is_wake_word(tokens[index]):
                rest = tokens[index + 1:]
                # "Alice Alice" wird gern doppelt transkribiert - führende
                # Weckwort-Wiederholungen gehören nicht in die Frage.
                while rest and self.is_wake_word(rest[0]):
                    rest = rest[1:]
                return " ".join(rest).strip(_WAKE_STRIP)
        return None

    def extract_query(self, text, alternatives=None):
        """Prüft auf das Weckwort und gibt den Rest der Äußerung zurück.

        Rückgabe ``None`` heißt: nicht an ALICE gerichtet, ignorieren.
        Die Alternativvorschläge der Spracherkennung werden mitgeprüft — oft
        steht der Name nur in der zweiten Variante richtig drin.
        """
        candidates = [text] + [alt for alt in (alternatives or []) if alt != text]
        best = None
        for candidate in candidates:
            rest = self._extract_from_one(candidate)
            if rest is None:
                continue
            # Die erste Variante mit echtem Inhalt gewinnt; sonst reicht "" (nur gerufen).
            if rest:
                return rest
            best = "" if best is None else best
        if best is not None:
            return best
        # Ohne Weckwort nur reagieren, wenn gerade ein Gespräch läuft.
        return text.strip() if self._in_follow_up() else None

    def is_stop_command(self, text, alternatives=None):
        """Erkennt ein Abbruchkommando in irgendeiner Erkennungsvariante."""
        for candidate in [text] + list(alternatives or []):
            normalized = " ".join(str(candidate).lower().split()).strip(_WAKE_STRIP)
            if not normalized:
                continue
            # Weckwort davor ist erlaubt: "Alice, stopp".
            tokens = [token.strip(_WAKE_STRIP) for token in normalized.split()]
            while tokens and self.is_wake_word(tokens[0]):
                tokens = tokens[1:]
            stripped = " ".join(tokens)
            if not stripped:
                continue
            # Nur kurze Äußerungen: "stopp" ja, "stopp mal kurz das Video" nein.
            if len(tokens) <= 3 and any(token in STOP_WORDS for token in tokens):
                return True
            if any(phrase in stripped for phrase in STOP_PHRASES):
                return True
        return False

    def stop_talking(self):
        """Bricht Sprachausgabe und laufende Antwort ab."""
        self._cancelled.set()
        stopped = self.brain.stop_speaking()
        self._follow_up_until = None
        self.stop_count += 1
        log_status("Abbruch durch Nutzer.")
        return stopped

    def _on_text(self, text, alternatives=None):
        self.last_heard = text

        # Zuerst prüfen - ein Abbruch muss auch durchkommen, während ALICE
        # spricht oder gerade eine Antwort erzeugt.
        if self.is_stop_command(text, alternatives):
            self.stop_talking()
            return

        # Während ALICE spricht, hört sie sich selbst über das Mikrofon. Alles
        # außer dem Abbruch wird in dieser Zeit verworfen.
        if self.brain.is_speaking:
            log_status("Eingabe ignoriert, ALICE spricht gerade.")
            return

        query = self.extract_query(text, alternatives)
        if query is None:
            return
        if not query:
            # Nur der Name gerufen: kurz bestätigen und auf die Frage warten.
            self._open_follow_up()
            self.brain.speak("Ja?")
            return
        if not self._busy.acquire(blocking=False):
            log_status("Sprachanfrage ignoriert, ALICE antwortet noch.")
            return
        self._cancelled.clear()
        threading.Thread(target=self._respond, args=(query,), daemon=True).start()

    def _open_follow_up(self):
        self._follow_up_until = datetime.now() + timedelta(seconds=FOLLOW_UP_SECONDS)

    def _respond(self, query):
        try:
            log_status(f"Sprachanfrage: {query}")
            reply = self.brain.get_response(query)
            if self._cancelled.is_set():
                # Während der Antwort abgebrochen: nichts mehr vorlesen.
                log_status("Antwort verworfen, Abbruch war schneller.")
                return
            self.exchange_count += 1
            if self.on_exchange:
                try:
                    self.on_exchange(query, reply)
                except Exception as exc:
                    log_status(f"on_exchange fehlgeschlagen: {exc}")
            self.brain.speak(reply)
            # Die Sprachsynthese dauert selbst ein paar Sekunden - in der Zeit
            # kann der Abbruch gekommen sein.
            if self._cancelled.is_set():
                self.brain.stop_speaking()
                return
            # Erst warten, bis sie ausgesprochen hat - sonst läuft das
            # Nachfrage-Fenster ab, während sie noch redet.
            self.brain.wait_for_speech()
            if not self._cancelled.is_set():
                self._open_follow_up()
        except Exception as exc:
            log_status(f"Sprachantwort fehlgeschlagen: {exc}")
            self.last_error = str(exc)
            if not self._cancelled.is_set():
                try:
                    self.brain.speak("Da ist etwas schiefgelaufen.")
                except Exception:
                    pass
        finally:
            self._busy.release()


class Assistant:
    """Bündelt Erinnerungsdienst und Sprachsteuerung hinter einem Schalter."""

    def __init__(self, brain, ntfy_topic="", wake_word=DEFAULT_WAKE_WORD, speak_reminders=True):
        self.brain = brain
        self.notifier = Notifier(brain, ntfy_topic=ntfy_topic, speak=speak_reminders)
        self.reminders = ReminderScheduler(brain, self.notifier)
        self.voice = VoiceListener(brain, wake_word=wake_word)
        self.voice_error = ""

    def start_reminders(self):
        return self.reminders.start()

    def stop_reminders(self):
        return self.reminders.stop()

    def start_voice(self):
        try:
            started = self.voice.start()
            self.voice_error = ""
            return started
        except Exception as exc:
            # Häufigster Fall: PyAudio fehlt oder das Mikrofon ist gesperrt.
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
            "voice_wake_word": self.voice.wake_word,
            "voice_exchanges": self.voice.exchange_count,
            "voice_stops": self.voice.stop_count,
            "voice_speaking": self.brain.is_speaking,
            "voice_last_heard": self.voice.last_heard,
            "voice_error": self.voice_error or self.voice.last_error,
            "push_enabled": bool(self.notifier.ntfy_topic),
        }
