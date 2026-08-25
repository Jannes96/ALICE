# ALICE

Ein persönlicher Sprachassistent für macOS. ALICE läuft als Hintergrunddienst,
verwaltet Termine, To-dos und Erinnerungen, hört auf ein Weckwort und meldet
sich von selbst, wenn eine Erinnerung fällig ist.

- **Chat** über eine Web-Oberfläche oder eine Desktop-App
- **Sprache**: Weckwort erkennen, antworten, per „Stopp" unterbrechen
- **Erinnerungen**, die als Mitteilung kommen und vorgelesen werden
- **Steuerung** über Menüleiste, Web-App oder Terminal
- **Modelle**: OpenAI oder Gemini, mit automatischem Wechsel bei Ausfall

Die Daten bleiben lokal in einer JSON-Datei. Nach außen gehen nur die Anfragen
an die gewählten Dienste (Sprachmodell, Spracherkennung, Sprachausgabe).

## Aufbau

![Architektur von ALICE](alice_architektur.svg)

Web-App, Erinnerungsdienst und Sprachsteuerung laufen in **einem** Prozess und
teilen sich dasselbe `AliceBrain`. Menüleiste, Web-UI und Terminal sind
austauschbare Fernbedienungen, die über HTTP mit diesem Dienst sprechen — nur
das Terminal startet und beendet ihn auch. Die Desktop-App geht einen eigenen
Weg und benutzt das Brain direkt, ohne Hintergrunddienst.

## Einrichtung

```zsh
git clone <repo-url> ALICE && cd ALICE
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Dann einen API-Schlüssel hinterlegen — entweder als Umgebungsvariable:

```zsh
export OPENAI_API_KEY="dein-schluessel"
```

…oder in der Web-App unter **Settings**. Die Eingaben landen in
`web/alice_settings.json`, die nicht im Repo liegt. Eine Vorlage dafür ist
`web/alice_settings.example.json`.

Standardmäßig nutzt ALICE OpenAI mit `gpt-5.4-nano`. Andere Wahl:

```zsh
export OPENAI_MODEL="gpt-5.4-nano"
export GEMINI_API_KEY="dein-gemini-schluessel"
export AI_PROVIDER="gemini"          # oder "openai", Standard: automatisch
```

Ohne `AI_PROVIDER` nimmt ALICE OpenAI, sofern ein Schlüssel gesetzt ist, sonst
Gemini.

### Starten

```zsh
python3 alice_ctl.py start      # Hintergrunddienst (empfohlen)
```

Danach öffnest du <http://127.0.0.1:8000>. Ohne Hintergrunddienst geht auch:

```zsh
cd web && python3 web_app.py    # nur die Web-Oberfläche
python3 main.py                 # Desktop-App
```

### Persönliche Note

ALICE spricht dich mit dem Namen aus deinem Profil an (in der Web-App unter
**Memories**). Charakterzüge lassen sich ergänzen:

```zsh
export ALICE_USER_NAME="Alex"
export ALICE_PERSONA="Du bist spielerisch und leicht sarkastisch, aber immer freundlich."
```

## Fish.Audio Stimme nutzen

```zsh
export OPENAI_API_KEY="DEIN_OPENAI_KEY"
export FISH_API_KEY="DEIN_FISH_KEY"
export FISH_VOICE_ID="DEINE_VOICE_ID"
python3 main.py
```

Wenn kein `FISH_API_KEY` gesetzt ist oder Fish.Audio fehlschlägt, nutzt Alice weiter die macOS-Stimme über `say`.

## Im Hintergrund laufen lassen

Der Hintergrunddienst startet die Web-App, den Erinnerungsdienst und optional
die Sprachsteuerung in einem Prozess.

```zsh
python3 alice_ctl.py start          # anschalten
python3 alice_ctl.py status         # läuft sie? was ist geplant?
python3 alice_ctl.py stop           # ausschalten
python3 alice_ctl.py logs           # Protokoll ansehen
```

Der Dienst überlebt das Schließen des Terminals. Einzelne Funktionen lassen sich
im laufenden Betrieb umschalten — per CLI oder über die Schalter links unten in
der Web-App:

```zsh
python3 alice_ctl.py reminders on   # Erinnerungsdienst
python3 alice_ctl.py voice on       # Sprachsteuerung
```

### In der Menüleiste

```zsh
python3 -m pip install rumps
python3 alice_menubar.py
```

Oben rechts erscheint ein Eintrag, dessen Symbol den Zustand zeigt:

| Symbol | Bedeutung |
|--------|-----------|
| `○` | Dienst aus |
| `●` | läuft, Mikrofon aus |
| `◉` | läuft und hört zu |
| `◍` | ALICE spricht gerade |

Im Menü stehen die nächste Erinnerung, Schalter für Sprachsteuerung und
Erinnerungen, ALICE an/aus sowie Verknüpfungen zu Web-App und Protokoll.
„Menüleiste beenden" schließt nur dieses Fenster — der Dienst läuft weiter.

### Beim Anmelden automatisch starten

launchd braucht absolute Pfade, die auf jedem Rechner anders sind. Deshalb
erzeugst du die Dateien lokal:

```zsh
python3 make_launchagent.py
```

Das Skript nennt am Ende die beiden Befehle zum Installieren (`cp` und
`launchctl load`) mit deinem Benutzernamen im Label. Wieder entfernen:

```zsh
launchctl unload ~/Library/LaunchAgents/com.<name>.alice.plist
rm ~/Library/LaunchAgents/com.<name>.alice.plist
```

Zwei Dinge dabei beachten: Unter launchd greifen die Exports aus deiner
Shell-Konfiguration **nicht**. Mit `--with-secrets` schreibt das Skript die
Schlüssel aus deiner Umgebung in die plist — bequem, aber sie stehen dann im
Klartext in der Datei. Und die Mikrofonberechtigung solltest du vorher einmal
manuell erteilen, weil Hintergrunddienste den Systemdialog oft nicht zeigen.

## An Termine erinnert werden

Alice erinnert nur, wenn du sie darum bittest — ein gespeicherter Termin allein
löst noch nichts aus. Im Chat oder per Sprache:

- „Erinnere mich morgen um 9 Uhr ans Anrufen"
- „Erinnere mich eine Stunde vor dem Zahnarzttermin"
- „Was hast du für mich geplant?"
- „Sag die Erinnerung ans Anrufen ab"

Fällige Erinnerungen kommen als macOS-Mitteilung und werden vorgelesen.

### Push aufs Handy (optional)

Mit einem [ntfy.sh](https://ntfy.sh)-Topic gehen Erinnerungen zusätzlich als
Push-Nachricht aufs Handy. Wähle ein schwer zu erratendes Topic — wer es kennt,
kann mitlesen:

```zsh
export ALICE_NTFY_TOPIC="dein-geheimes-topic"
python3 alice_ctl.py start
```

Ohne diese Variable verlässt nichts deinen Rechner.

## Sprachsteuerung

Dafür wird PyAudio gebraucht:

```zsh
brew install portaudio
python3 -m pip install PyAudio
python3 alice_ctl.py start --voice
```

Sag „Alice" und danach direkt deine Frage — zum Beispiel „Alice, was steht heute
an?". Wichtig: das Weckwort gehört **an den Satzanfang** (die ersten zwei Wörter
werden geprüft, „Hey Alice, …" geht also auch). Nach ihrer Antwort kannst du
15 Sekunden lang ohne erneutes Weckwort weitersprechen.

### Wenn sie nicht reagiert

Googles deutsche Spracherkennung hört „Alice" oft als gängige deutsche Wörter —
im Protokoll tauchte durchgehend „alles" auf. Alice akzeptiert solche Verhörer
inzwischen (`alles`, `alis`, `ellis`, `elise` …), prüft zusätzlich die
Alternativvorschläge der Erkennung und vergleicht unbekannte Wörter unscharf.

Was tatsächlich ankommt, steht im Protokoll:

```zsh
python3 alice_ctl.py logs -n 40
```

Taucht dort ein Verhörer auf, den Alice noch nicht kennt, ergänze ihn:

```zsh
export ALICE_WAKE_VARIANTS="alissa,elis"
```

Ein Weckwort, das nicht mit einem deutschen Wort kollidiert, funktioniert
grundsätzlich besser:

```zsh
export ALICE_WAKE_WORD="computer"
```

### Alice unterbrechen

Sag **„Stopp"** (oder „halt", „sei still", „hör auf", „aufhören") — sie bricht
sofort mitten im Satz ab. Das Weckwort braucht es dafür nicht, und es
funktioniert auch, während sie noch an der Antwort arbeitet.

Damit sie sich nicht selbst zuhört, ignoriert Alice während des Sprechens alle
Eingaben außer dem Abbruch.

### Das richtige Mikrofon wählen

Wichtigste Stellschraube. Das eingebaute MacBook-Mikrofon ist ein Mehrkanal-Array
und liefert einkanalig geöffnet ein extrem schwaches Signal (gemessen: Ruhepegel
4 gegenüber 220 beim iPhone-Mikrofon im selben Raum). Damit versteht die
Spracherkennung praktisch nichts, egal wie man die Schwelle einstellt.

Wähle deshalb ein Gerät per Index oder Namensteil:

```zsh
export ALICE_MIC_DEVICE="iphone"     # oder ein Index wie "0"
python3 alice_ctl.py restart --voice
```

Welche Geräte es gibt und welches taugt, zeigt `alice_mic_check.py`. Erwischt
Alice beim Start ein zu leises Gerät, schreibt sie eine Warnung samt Geräteliste
ins Protokoll.

### Mikrofon ausmessen

Reagiert Alice gar nicht oder auf jedes Geräusch, miss das Mikrofon aus, statt
Werte zu raten. Das Skript misst Ruhe- und Sprechpegel, nennt die passende
Schwelle und zeigt, was die Spracherkennung von dir versteht:

```zsh
python3 alice_ctl.py voice off
python3 alice_mic_check.py
```

### Mikrofon-Empfindlichkeit

Reagiert Alice auf jedes Geräusch oder umgekehrt gar nicht, lässt sich die
Schwelle nachziehen (Standard 300, höher = unempfindlicher):

Standardmäßig richtet sich die Schwelle nach dem gemessenen Ruhepegel
(Ruhepegel × 3, mindestens 35). Ein fester Wert überschreibt das:

```zsh
export ALICE_MIC_MIN_THRESHOLD="60"    # fester Wert aus alice_mic_check.py
export ALICE_MIC_THRESHOLD_FACTOR="3"  # oder nur den Faktor ändern
export ALICE_MIC_CALIBRATION="3.0"     # Sekunden Kalibrierung beim Start
export ALICE_MIC_PAUSE="1.1"           # Sekunden Pause, die einen Satz beendet
export ALICE_MIC_PHRASE_LIMIT="15"     # maximale Länge einer Äußerung
```

Werden deine Sätze mittendrin abgeschnitten, erhöhe `ALICE_MIC_PAUSE` und
`ALICE_MIC_PHRASE_LIMIT`.

Zum Verstehen schickt Alice die Aufnahmen an Googles Spracherkennung. Solange
die Sprachsteuerung an ist, passiert das mit allem, was das Mikrofon aufnimmt —
deshalb ist sie standardmäßig aus.

## Welche Daten wohin gehen

Alles Persönliche bleibt auf deinem Rechner. Diese Dateien entstehen im Betrieb
und sind bewusst **nicht** Teil des Repos:

| Datei | Inhalt |
|-------|--------|
| `memory/alice.json` | Profil, Termine, To-dos, Erinnerungen, Chatverlauf |
| `memory/*.ics` | exportierter Kalender |
| `memory/speech/`, `web/generated/` | erzeugte Sprachausgaben |
| `web/alice_settings.json` | API-Schlüssel |
| `.run/` | Protokoll, enthält transkribierte Äußerungen |

Nach außen gehen nur: Prompts an OpenAI bzw. Gemini, Audioaufnahmen an Googles
Spracherkennung (nur bei aktiver Sprachsteuerung — sie ist standardmäßig aus)
und Antworttexte an Fish.Audio, falls eine Stimme eingerichtet ist. Ohne
gesetztes `ALICE_NTFY_TOPIC` werden keine Push-Nachrichten verschickt.

Die Web-App hat **keine Anmeldung**. Sie hört nur auf `127.0.0.1` und sollte
niemals ungeschützt ins offene Internet gestellt werden.

## Lizenz

MIT — siehe [LICENSE](LICENSE).
