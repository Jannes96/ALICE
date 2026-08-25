"""Autostart-Dateien für macOS erzeugen.

launchd braucht absolute Pfade. Die sind auf jedem Rechner anders und gehören
deshalb nicht ins Repo — dieses Skript erzeugt sie lokal:

    python3 make_launchagent.py

Danach installieren (der Befehl wird am Ende ausgegeben):

    cp com.<label>.alice.plist ~/Library/LaunchAgents/
    launchctl load ~/Library/LaunchAgents/com.<label>.alice.plist
"""

import argparse
import getpass
import os
import sys
from pathlib import Path
from xml.sax.saxutils import escape

PROJECT_ROOT = Path(__file__).resolve().parent

# Umgebungsvariablen, die in die plist übernommen werden, falls gesetzt.
# Unter launchd greifen die Exports aus der Shell-Konfiguration nicht.
FORWARDED_VARS = (
    "OPENAI_API_KEY", "GEMINI_API_KEY", "AI_PROVIDER",
    "FISH_API_KEY", "FISH_VOICE_ID",
    "ALICE_MIC_DEVICE", "ALICE_WAKE_WORD", "ALICE_WAKE_VARIANTS",
    "ALICE_NTFY_TOPIC", "ALICE_USER_NAME", "ALICE_PERSONA", "ALICE_PORT",
)


def project_python():
    for candidate in (".venv-2", ".venv-1", ".venv", "venv", "env"):
        interpreter = PROJECT_ROOT / candidate / "bin" / "python"
        if interpreter.exists():
            return str(interpreter)
    return sys.executable


def environment_block(include_secrets):
    values = {}
    for name in FORWARDED_VARS:
        value = os.getenv(name, "").strip()
        if not value:
            continue
        if not include_secrets and name.endswith(("_KEY", "_ID")):
            continue
        values[name] = value
    if not values:
        return ""
    rows = "\n".join(
        f"    <key>{name}</key>\n    <string>{escape(value)}</string>"
        for name, value in values.items()
    )
    return f"\n  <key>EnvironmentVariables</key>\n  <dict>\n{rows}\n  </dict>\n"


def build_plist(label, script, keep_alive, include_secrets):
    log = PROJECT_ROOT / ".run" / f"{script.stem}.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{label}</string>

  <key>ProgramArguments</key>
  <array>
    <string>{escape(project_python())}</string>
    <string>{escape(str(script))}</string>
  </array>

  <key>WorkingDirectory</key>
  <string>{escape(str(PROJECT_ROOT))}</string>

  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <{"true" if keep_alive else "false"}/>
{environment_block(include_secrets)}
  <key>StandardOutPath</key>
  <string>{escape(str(log))}</string>
  <key>StandardErrorPath</key>
  <string>{escape(str(log))}</string>
</dict>
</plist>
"""


def main():
    parser = argparse.ArgumentParser(description="Autostart-Dateien für macOS erzeugen.")
    parser.add_argument(
        "--label",
        default=getpass.getuser(),
        help="Namensbestandteil der plist, Standard: aktueller Benutzername",
    )
    parser.add_argument(
        "--with-secrets",
        action="store_true",
        help="API-Schlüssel aus der Umgebung mit in die plist schreiben "
             "(bequem, aber die Datei enthält dann Klartext-Schlüssel)",
    )
    args = parser.parse_args()

    (PROJECT_ROOT / ".run").mkdir(exist_ok=True)
    targets = [
        (f"com.{args.label}.alice", PROJECT_ROOT / "alice_service.py", True),
        (f"com.{args.label}.alice.menubar", PROJECT_ROOT / "alice_menubar.py", False),
    ]

    print(f"Interpreter: {project_python()}\n")
    for label, script, keep_alive in targets:
        if not script.exists():
            print(f"  übersprungen, fehlt: {script.name}")
            continue
        target = PROJECT_ROOT / f"{label}.plist"
        target.write_text(build_plist(label, script, keep_alive, args.with_secrets))
        print(f"  erzeugt: {target.name}")

    print("\nInstallieren:")
    for label, script, _ in targets:
        if script.exists():
            print(f"  cp {label}.plist ~/Library/LaunchAgents/")
            print(f"  launchctl load ~/Library/LaunchAgents/{label}.plist")
    if not args.with_secrets:
        print("\nHinweis: Ohne --with-secrets stehen keine API-Schlüssel in der plist.")
        print("Unter launchd greifen deine Shell-Exports nicht — ohne Schlüssel")
        print("startet ALICE zwar, kann aber keine Antworten erzeugen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
