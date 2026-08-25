"""Mikrofon ausmessen und die richtige Schwelle ermitteln.

Rät nicht, sondern misst: erst die Stille im Raum, dann deine Stimme. Daraus
ergibt sich die Schwelle, ab der ALICE eine Aufnahme startet — und zum Schluss
zeigt das Skript, was die Spracherkennung tatsächlich verstanden hat.

    python3 alice_mic_check.py

ALICE sollte dabei aus sein, damit sich beide nicht ums Mikrofon streiten:

    python3 alice_ctl.py voice off
"""

import audioop
import sys
import time

try:
    import speech_recognition as sr
except ImportError:
    sys.exit("SpeechRecognition fehlt: python3 -m pip install SpeechRecognition")


SAMPLE_CHUNK = 1024


def measure(source, recognizer, seconds, label):
    """Misst den Lautstärkepegel über die gegebene Dauer."""
    values = []
    deadline = time.monotonic() + seconds
    bar_width = 40
    while time.monotonic() < deadline:
        buffer = source.stream.read(SAMPLE_CHUNK)
        if not buffer:
            break
        energy = audioop.rms(buffer, source.SAMPLE_WIDTH)
        values.append(energy)
        filled = min(bar_width, int(energy / 4000 * bar_width))
        remaining = deadline - time.monotonic()
        print(
            f"\r  {label}: {energy:6.0f} |{'█' * filled}{' ' * (bar_width - filled)}| "
            f"noch {remaining:3.1f}s",
            end="",
            flush=True,
        )
    print()
    return values


def summarize(values):
    if not values:
        return {"min": 0, "mean": 0, "max": 0, "p90": 0}
    ordered = sorted(values)
    return {
        "min": ordered[0],
        "mean": sum(ordered) / len(ordered),
        "max": ordered[-1],
        "p90": ordered[int(len(ordered) * 0.9) - 1],
    }


def survey_devices(recognizer):
    """Misst kurz den Ruhepegel jedes Eingabegeräts.

    Ein Gerät, das fast nichts liefert, ist die häufigste Ursache dafür, dass
    die Spracherkennung nichts versteht — das sieht man hier sofort.
    """
    try:
        names = sr.Microphone.list_microphone_names()
    except Exception as exc:
        print(f"  Geräteliste nicht lesbar: {exc}")
        return {}

    print("\nVerfügbare Eingänge (Ruhepegel, je 1,5s):")
    levels = {}
    for index, name in enumerate(names):
        try:
            with sr.Microphone(device_index=index) as source:
                values = []
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    values.append(
                        audioop.rms(source.stream.read(SAMPLE_CHUNK), source.SAMPLE_WIDTH)
                    )
            level = sum(values) / len(values) if values else 0
            levels[index] = level
            verdict = "  <-- zu leise, unbrauchbar" if level < 15 else ""
            print(f"  [{index}] {name:34} {level:7.0f}{verdict}")
        except Exception as exc:
            print(f"  [{index}] {name:34} nicht nutzbar ({type(exc).__name__})")
    return levels


def choose_device(levels):
    usable = {i: v for i, v in levels.items() if v >= 15}
    if not usable:
        return None
    # Das lauteste brauchbare Gerät gewinnt.
    return max(usable, key=lambda index: levels[index])


def main():
    recognizer = sr.Recognizer()

    print("\nMikrofon-Test für ALICE")
    print("=" * 58)

    levels = survey_devices(recognizer)
    device_index = choose_device(levels)
    if levels and device_index is None:
        print("\nKein Gerät liefert ein brauchbares Signal.")
        print("Prüfe Systemeinstellungen > Ton > Eingabe (Eingangslautstärke)")
        print("oder schließe ein externes Mikrofon an.")
        return 1

    try:
        microphone = sr.Microphone(device_index=device_index)
    except Exception as exc:
        sys.exit(f"Mikrofon nicht verfügbar: {exc}")

    try:
        names = sr.Microphone.list_microphone_names()
        chosen = names[device_index] if device_index is not None else "Systemstandard"
        print(f"\nGetestet wird: [{device_index}] {chosen}")
    except Exception:
        pass

    with microphone as source:
        print("\n[1/2] Bitte 3 Sekunden STILL sein — ich messe den Raum.")
        time.sleep(0.6)
        ambient = summarize(measure(source, recognizer, 3.0, "Stille "))
        print(f"      Ruhepegel: Mittel {ambient['mean']:.0f}, Spitze {ambient['max']:.0f}")

        print("\n[2/2] Sag jetzt 6 Sekunden lang normal:")
        print('      "Alice, was steht heute an?"  (ruhig mehrfach wiederholen)')
        time.sleep(1.2)
        speech = summarize(measure(source, recognizer, 6.0, "Stimme "))
        print(f"      Sprechpegel: Mittel {speech['mean']:.0f}, "
              f"90%-Wert {speech['p90']:.0f}, Spitze {speech['max']:.0f}")

    print("\n" + "=" * 58)
    if speech["max"] < ambient["max"] * 1.5:
        print("Deine Stimme hebt sich kaum von der Stille ab.")
        print("Sprich näher am Mikrofon oder dreh die Eingangslautstärke hoch:")
        print("  Systemeinstellungen > Ton > Eingabe > Eingangslautstärke")
        return 1

    # Zwischen Ruhespitze und Sprechmittel legen, näher an der Stille, damit
    # auch leisere Silben noch auslösen.
    recommended = int(ambient["max"] + (speech["mean"] - ambient["max"]) * 0.35)
    recommended = max(recommended, int(ambient["max"] * 1.4) + 5)
    print(f"Empfohlene Schwelle: {recommended}")
    print(f"  (Stille bis {ambient['max']:.0f}, Sprache ab etwa {speech['mean']:.0f})")
    print("\nSo übernimmst du die Einstellungen:\n")
    if device_index is not None:
        print(f'  export ALICE_MIC_DEVICE="{device_index}"')
    print(f'  export ALICE_MIC_MIN_THRESHOLD="{recommended}"')
    print("  python3 alice_ctl.py restart --voice")

    print("\n" + "=" * 58)
    print("Erkennungstest: sag noch einmal \"Alice, was steht heute an?\"")
    recognizer.energy_threshold = recommended
    recognizer.dynamic_energy_threshold = False
    recognizer.pause_threshold = 1.1
    with microphone as source:
        try:
            audio = recognizer.listen(source, timeout=8, phrase_time_limit=8)
        except sr.WaitTimeoutError:
            print("  Nichts gehört — die Schwelle ist vermutlich noch zu hoch.")
            return 1
    print("  Aufnahme läuft durch die Spracherkennung...")
    try:
        result = recognizer.recognize_google(audio, language="de-DE", show_all=True)
    except sr.RequestError as exc:
        print(f"  Spracherkennung nicht erreichbar: {exc}")
        return 1
    if not result or not result.get("alternative"):
        print("  Kein Text erkannt. Sprich etwas lauter oder deutlicher.")
        return 1

    transcripts = [a["transcript"] for a in result["alternative"] if a.get("transcript")]
    print("\n  Verstanden wurde:")
    for index, transcript in enumerate(transcripts, 1):
        print(f"    {index}. {transcript}")

    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    from assistant import VoiceListener

    listener = VoiceListener.__new__(VoiceListener)
    listener.wake_word = "alice"
    listener.variants = VoiceListener._build_variants(listener)
    hit = next((t for t in transcripts if listener._extract_from_one(t) is not None), None)
    print()
    if hit:
        print(f"  ALICE erkennt das Weckwort in: \"{hit}\"")
        print("  Passt — mit der Schwelle oben sollte es funktionieren.")
    else:
        first_words = {t.split()[0].lower() for t in transcripts if t.split()}
        print("  Kein Weckwort erkannt. Ergänze die gehörten Varianten:")
        print(f'    export ALICE_WAKE_VARIANTS="{",".join(sorted(first_words))}"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
