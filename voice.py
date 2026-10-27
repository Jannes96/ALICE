"""Sprachsteuerung in zwei Stufen.

Der alte Ansatz schickte alles Gehörte an Googles Spracherkennung und suchte
das Weckwort im Ergebnis. Das kann nicht funktionieren: Die Aufnahme wird an
Sprechpausen geschnitten, und "Alice, wann hat Lena Geburtstag?" zerfällt in
zwei Segmente — das Weckwort landet im einen, die Frage im anderen.

Hier läuft es getrennt:

1. Ein lokales Modell (openWakeWord) hört durchgehend auf genau ein Wort.
   Kein Netz, keine Segmentierung, nichts verlässt den Rechner.
2. Erst wenn es anschlägt, wird die Frage aufgenommen und zur Erkennung
   geschickt.

Beides teilt sich einen einzigen Audiostrom, damit das Gerät nicht ständig
geöffnet und geschlossen wird.
"""

import threading
import time

from brain import log_status

# openWakeWord erwartet 16 kHz, 16 Bit, mono, in Blöcken von 1280 Samples (80 ms).
SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280
FRAME_BYTES = FRAME_SAMPLES * 2

DEFAULT_WAKE_MODEL = "hey_jarvis"
# Ab diesem Wert gilt das Weckwort als erkannt (0..1).
WAKE_THRESHOLD = 0.5
# Nach einem Treffer kurz sperren, damit ein Wort nicht mehrfach auslöst.
WAKE_COOLDOWN_SECONDS = 2.0

# Aufnahme der Frage: bricht ab nach so viel Stille am Stück ...
COMMAND_SILENCE_SECONDS = 1.1
# ... spätestens aber nach dieser Gesamtdauer.
COMMAND_MAX_SECONDS = 12.0
# Wie lange auf den Sprechbeginn gewartet wird, bevor abgebrochen wird.
COMMAND_LEAD_SECONDS = 3.0

# Abbruchkommandos. Werden nach der Erkennung geprüft, damit "Alice, stopp"
# nichts auslöst außer dem Verstummen.
STOP_WORDS = {
    "stop", "stopp", "halt", "still", "ruhe", "abbrechen", "abbruch",
    "aufhören", "aufhoeren", "genug", "danke", "nichts",
}


class VoiceLoop:
    """Hört auf das Weckwort und beantwortet, was danach kommt."""

    def __init__(self, brain, wake_model=DEFAULT_WAKE_MODEL, on_exchange=None):
        self.brain = brain
        self.wake_model = wake_model
        self.on_exchange = on_exchange

        self._thread = None
        self._stop = threading.Event()
        self._active = False
        self._model = None

        self.last_error = ""
        self.last_heard = ""
        self.exchange_count = 0
        self.wake_count = 0
        self.last_score = 0.0

    @property
    def running(self):
        return self._active

    # --- Start und Stopp -------------------------------------------------

    def start(self):
        if self._active:
            return False
        # Fehlende Abhängigkeiten sollen beim Einschalten auffallen, nicht
        # später still im Thread verschwinden.
        self._load_model()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="alice-voice", daemon=True)
        self._thread.start()
        self._active = True
        log_status(f"Sprachsteuerung aktiv (Weckwort-Modell: {self.wake_model}).")
        return True

    def stop(self):
        if not self._active:
            return False
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=6)
        self._thread = None
        self._active = False
        log_status("Sprachsteuerung gestoppt.")
        return True

    def _load_model(self):
        try:
            from openwakeword.model import Model
        except ImportError as exc:
            raise RuntimeError(
                "openWakeWord fehlt. Installiere es mit: "
                "python3 -m pip install openwakeword"
            ) from exc
        try:
            import pyaudio  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "PyAudio fehlt, deshalb gibt es keinen Mikrofonzugriff. "
                "Installiere es mit: brew install portaudio && "
                "python3 -m pip install PyAudio"
            ) from exc
        self._model = Model(wakeword_models=[self.wake_model], inference_framework="onnx")
        return self._model

    # --- Audiostrom ------------------------------------------------------

    def _open_stream(self, pyaudio_module):
        audio = pyaudio_module.PyAudio()
        device = self.brain.preferred_mic
        stream = audio.open(
            rate=SAMPLE_RATE,
            channels=1,
            format=pyaudio_module.paInt16,
            input=True,
            input_device_index=device,
            frames_per_buffer=FRAME_SAMPLES,
        )
        return audio, stream

    def _run(self):
        import numpy as np
        import pyaudio

        try:
            audio, stream = self._open_stream(pyaudio)
        except Exception as exc:
            self.last_error = str(exc)
            log_status(f"Mikrofon konnte nicht geöffnet werden: {exc}")
            self._active = False
            return

        log_status(f"Höre auf das Weckwort ({self.brain.active_mic_name or 'Systemstandard'}).")
        blockiert_bis = 0.0
        try:
            while not self._stop.is_set():
                frame = self._read(stream)
                if frame is None:
                    continue

                # Während ALICE spricht, hört sie sich selbst — in der Zeit
                # kein Weckwort auswerten, sonst löst sie sich selbst aus.
                if self.brain.is_speaking:
                    continue
                if time.monotonic() < blockiert_bis:
                    continue

                samples = np.frombuffer(frame, dtype=np.int16)
                treffer = self._model.predict(samples)
                score = float(treffer.get(self.wake_model, 0.0))
                self.last_score = score
                if score < WAKE_THRESHOLD:
                    continue

                self.wake_count += 1
                log_status(f"Weckwort erkannt (Sicherheit {score:.2f}).")
                blockiert_bis = time.monotonic() + WAKE_COOLDOWN_SECONDS
                self._model.reset()
                self._handle_wake(stream)
        except Exception as exc:
            self.last_error = str(exc)
            log_status(f"Sprachschleife abgebrochen: {exc}")
        finally:
            try:
                stream.stop_stream()
                stream.close()
                audio.terminate()
            except Exception:
                pass
            self._active = False

    def _read(self, stream):
        try:
            return stream.read(FRAME_SAMPLES, exception_on_overflow=False)
        except TypeError:
            # Ältere PyAudio-Versionen kennen das Schlüsselwort nicht.
            try:
                return stream.read(FRAME_SAMPLES)
            except Exception:
                return None
        except Exception:
            return None

    # --- Nach dem Weckwort ----------------------------------------------

    def _handle_wake(self, stream):
        self.brain.stop_speaking()
        rohdaten = self._capture_command(stream)
        if not rohdaten:
            log_status("Nach dem Weckwort kam nichts.")
            return
        text = self._recognize(rohdaten)
        if not text:
            return
        self.last_heard = text
        if self._is_stop(text):
            log_status("Abbruch durch Nutzer.")
            self.brain.stop_speaking()
            return
        self._respond(text)

    def _capture_command(self, stream):
        """Nimmt auf, bis eine Sprechpause kommt oder die Zeit abläuft."""
        import audioop

        blöcke = []
        stille = 0.0
        gesprochen = False
        start = time.monotonic()
        frame_dauer = FRAME_SAMPLES / SAMPLE_RATE
        schwelle = max(120, (self.brain.mic_noise_level or 0) * 3)

        while not self._stop.is_set():
            if time.monotonic() - start > COMMAND_MAX_SECONDS:
                break
            frame = self._read(stream)
            if frame is None:
                break
            pegel = audioop.rms(frame, 2)
            blöcke.append(frame)

            if pegel >= schwelle:
                gesprochen = True
                stille = 0.0
                continue

            stille += frame_dauer
            if gesprochen and stille >= COMMAND_SILENCE_SECONDS:
                break
            if not gesprochen and stille >= COMMAND_LEAD_SECONDS:
                return b""
        return b"".join(blöcke) if gesprochen else b""

    def _recognize(self, rohdaten):
        import speech_recognition as sr

        recognizer = sr.Recognizer()
        audio = sr.AudioData(rohdaten, SAMPLE_RATE, 2)
        try:
            ergebnis = recognizer.recognize_google(audio, language="de-DE", show_all=True)
        except sr.RequestError as exc:
            self.last_error = f"Spracherkennung nicht erreichbar: {exc}"
            log_status(self.last_error)
            return ""
        except Exception as exc:
            self.last_error = str(exc)
            return ""
        if not ergebnis or not ergebnis.get("alternative"):
            log_status("Frage nicht verstanden.")
            return ""
        text = ergebnis["alternative"][0].get("transcript", "").strip()
        log_status(f"Verstanden: {text}")
        return text

    def _is_stop(self, text):
        wörter = [w.strip(" ,.?!:;-").lower() for w in text.split()]
        return bool(wörter) and len(wörter) <= 3 and any(w in STOP_WORDS for w in wörter)

    def _respond(self, frage):
        try:
            antwort = self.brain.get_response(frage)
            self.exchange_count += 1
            if self.on_exchange:
                try:
                    self.on_exchange(frage, antwort)
                except Exception as exc:
                    log_status(f"on_exchange fehlgeschlagen: {exc}")
            self.brain.speak(antwort)
        except Exception as exc:
            self.last_error = str(exc)
            log_status(f"Antwort fehlgeschlagen: {exc}")
            try:
                self.brain.speak("Da ist etwas schiefgelaufen.")
            except Exception:
                pass
