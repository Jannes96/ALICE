# ALICE

Eine persönliche Terminassistentin für macOS. Du schreibst ihr in normaler
Sprache, sie trägt Termine ein und erinnert dich daran.

> „Trag den Zahnarzt am 12. November um 15 Uhr ein."
> „Erinnere mich eine Stunde vorher."
> „Welche Termine habe ich nächste Woche?"

Sie läuft als Hintergrunddienst. Fällige Erinnerungen kommen als
macOS-Mitteilung, auf Wunsch zusätzlich als Push aufs Handy. Alle Daten
bleiben lokal in einer JSON-Datei.

## Einrichtung

```zsh
git clone <repo-url> ALICE && cd ALICE
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Einen OpenAI-Schlüssel hinterlegen — als Umgebungsvariable:

```zsh
export OPENAI_API_KEY="dein-schluessel"
```

…oder später in der Oberfläche unter **Einstellungen**. Die Eingaben landen in
`web/alice_settings.json`, die nicht im Repo liegt (Vorlage:
`web/alice_settings.example.json`).

## Starten

```zsh
python3 alice_ctl.py start      # Dienst im Hintergrund
python3 alice_ctl.py status     # läuft sie? was ist geplant?
python3 alice_ctl.py stop
python3 alice_ctl.py logs       # Protokoll ansehen
```

Danach öffnest du <http://127.0.0.1:8000>. Der Dienst überlebt das Schließen
des Terminals.

### Beim Anmelden automatisch starten

```zsh
python3 make_launchagent.py
```

Das Skript erzeugt die `.plist` mit den Pfaden deines Rechners und nennt die
beiden Befehle zum Installieren. Beachte: Unter launchd greifen die Exports aus
deiner Shell-Konfiguration nicht — mit `--with-secrets` schreibt das Skript den
Schlüssel in die Datei, dann steht er dort im Klartext.

## Erinnerungen

Ein gespeicherter Termin löst von sich aus **nichts** aus. Du bittest darum:

- „Erinnere mich eine Stunde vor dem Zahnarzttermin"
- „Erinnere mich morgen um 9 Uhr ans Anrufen"
- „Was hast du für mich geplant?"
- „Sag die Erinnerung ab"

Der Dienst sieht alle 20 Sekunden nach, was fällig ist, und meldet sich dann
genau einmal.

### Push aufs Handy (optional)

Mit einem [ntfy.sh](https://ntfy.sh)-Topic gehen Erinnerungen zusätzlich als
Push-Nachricht. Wähle ein schwer zu erratendes Topic — wer es kennt, kann
mitlesen:

```zsh
export ALICE_NTFY_TOPIC="dein-geheimes-topic"
```

Ohne diese Variable verlässt nichts deinen Rechner außer den Anfragen an OpenAI.

## Aufbau

![Aufbau von ALICE](alice_architektur.svg)

Vier Python-Dateien, eine Weboberfläche ohne Framework, kein Build-Schritt:

| Datei | Aufgabe |
|-------|---------|
| `brain.py` | Prompt bauen, mit OpenAI sprechen, sieben Termin-Werkzeuge ausführen |
| `assistant.py` | Erinnerungsdienst und Zustellung der Meldungen |
| `database.py` | Lesen und Schreiben der JSON-Datei |
| `alice_service.py` | Startet Weboberfläche und Erinnerungsdienst in einem Prozess |
| `alice_ctl.py` | An, aus, Status, Protokoll |
| `web/` | FastAPI und die Oberfläche |

Relative Datumsangaben wie „morgen" oder „nächsten Dienstag" rechnet Python
aus und legt sie dem Modell fertig vor — das ist zuverlässiger, als das
Sprachmodell rechnen zu lassen.

### Persönliche Note

ALICE spricht dich mit dem Namen aus `memory/alice.json` an. Ergänzen lässt
sich das über:

```zsh
export ALICE_USER_NAME="Alex"
export ALICE_PERSONA="Du bist knapp und leicht trocken im Ton."
```

## Welche Daten wohin gehen

Alles Persönliche bleibt lokal und ist **nicht** Teil des Repos:

| Datei | Inhalt |
|-------|--------|
| `memory/alice.json` | Termine, geplante Erinnerungen, Profil, Chatverlauf |
| `memory/*.ics` | exportierter Kalender |
| `web/alice_settings.json` | API-Schlüssel |
| `.run/` | Protokoll |

Nach außen gehen nur die Anfragen an OpenAI und — falls eingerichtet — die
Push-Nachrichten an ntfy.

Die Weboberfläche hat **keine Anmeldung**. Sie hört nur auf `127.0.0.1` und
gehört niemals ungeschützt ins offene Internet.

## Wenn Antworten lange dauern

Ist IPv6 in deinem Netz defekt, versucht Python es trotzdem zuerst und wartet
rund 60 Sekunden in die Zeitüberschreitung. ALICE bindet ihre Verbindungen
deshalb fest auf IPv4. Prüfen kannst du das so:

```zsh
curl -6 --max-time 10 https://api.openai.com/v1/models
curl -4 --max-time 10 https://api.openai.com/v1/models
```

Schlägt die erste Zeile fehl und die zweite nicht, ist das die Ursache.

## Lizenz

MIT — siehe [LICENSE](LICENSE).
