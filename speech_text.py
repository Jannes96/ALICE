"""Macht geschriebenen Text sprechbar.

Sprachausgaben lesen "08.07.2026" als Ziffernfolge vor. Fish.Audio bringt zwar
einen ``normalize``-Schalter mit, der greift laut Dokumentation aber nur für
Englisch und Chinesisch — Deutsch müssen wir selbst aufbereiten.

Das Ergebnis geht ausschließlich an die Stimme. Im Chat bleibt der geschriebene
Text stehen, wo ein Datum als "08.07.2026" besser aufgehoben ist.

    >>> to_spoken("Termin am 08.07.2026 um 15:00 Uhr")
    'Termin am achten Juli zweitausendsechsundzwanzig um fünfzehn Uhr'
"""

import re

ONES = (
    "null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht",
    "neun", "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn",
    "sechzehn", "siebzehn", "achtzehn", "neunzehn",
)
TENS = {
    2: "zwanzig", 3: "dreißig", 4: "vierzig", 5: "fünfzig",
    6: "sechzig", 7: "siebzig", 8: "achtzig", 9: "neunzig",
}
MONTHS = (
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
)
# Ordnungszahlen 1-31 als Stamm; die Endung hängt vom Satz ab ("am achten").
ORDINAL_STEMS = {
    1: "erst", 2: "zweit", 3: "dritt", 4: "viert", 5: "fünft", 6: "sechst",
    7: "siebt", 8: "acht", 9: "neunt", 10: "zehnt", 11: "elft", 12: "zwölft",
    13: "dreizehnt", 14: "vierzehnt", 15: "fünfzehnt", 16: "sechzehnt",
    17: "siebzehnt", 18: "achtzehnt", 19: "neunzehnt", 20: "zwanzigst",
    21: "einundzwanzigst", 22: "zweiundzwanzigst", 23: "dreiundzwanzigst",
    24: "vierundzwanzigst", 25: "fünfundzwanzigst", 26: "sechsundzwanzigst",
    27: "siebenundzwanzigst", 28: "achtundzwanzigst", 29: "neunundzwanzigst",
    30: "dreißigst", 31: "einunddreißigst",
}

# Abkürzungen, die sonst Buchstabe für Buchstabe oder gar nicht gelesen werden.
ABBREVIATIONS = {
    r"\bz\.\s?B\.": "zum Beispiel",
    r"\bu\.\s?a\.": "unter anderem",
    r"\bd\.\s?h\.": "das heißt",
    r"\bbzw\.": "beziehungsweise",
    r"\bca\.": "circa",
    r"\busw\.": "und so weiter",
    r"\bevtl\.": "eventuell",
    r"\binkl\.": "inklusive",
    r"\bggf\.": "gegebenenfalls",
    r"\bNr\.": "Nummer",
    r"\bMin\.": "Minuten",
    r"\bStd\.": "Stunden",
}

# Kürzel, die als Buchstaben gesprochen gehören. Leerzeichen zwingen die
# Sprachausgabe dazu, sie einzeln zu lesen statt daraus ein Wort zu bauen.
ACRONYMS = {
    "ICS": "I C S", "API": "A P I", "URL": "U R L", "PDF": "P D F",
    "TTS": "T T S", "CSV": "C S V", "JSON": "Jason", "HTTP": "H T T P",
    "USB": "U S B", "KI": "K I", "PC": "P C", "CPU": "C P U",
}


def cardinal(number):
    """Grundzahl in Worten: 26 -> 'sechsundzwanzig'."""
    number = int(number)
    if number < 0:
        return "minus " + cardinal(-number)
    if number < 20:
        return ONES[number]
    if number < 100:
        unit, ten = number % 10, number // 10
        if unit == 0:
            return TENS[ten]
        return f"{'ein' if unit == 1 else ONES[unit]}und{TENS[ten]}"
    if number < 1000:
        hundred, rest = number // 100, number % 100
        prefix = "ein" if hundred == 1 else ONES[hundred]
        return f"{prefix}hundert{cardinal(rest) if rest else ''}"
    if number < 1000000:
        thousand, rest = number // 1000, number % 1000
        prefix = "ein" if thousand == 1 else cardinal(thousand)
        return f"{prefix}tausend{cardinal(rest) if rest else ''}"
    return str(number)


def ordinal(day, ending="en"):
    """Ordnungszahl für Datumsangaben: 8 -> 'achten'."""
    stem = ORDINAL_STEMS.get(int(day))
    return f"{stem}{ending}" if stem else str(day)


def year_in_words(year):
    """Jahreszahl: 1985 -> 'neunzehnhundertfünfundachtzig', 2026 -> 'zweitausendsechsundzwanzig'."""
    year = int(year)
    if 1100 <= year < 2000:
        hundreds, rest = year // 100, year % 100
        return f"{cardinal(hundreds)}hundert{cardinal(rest) if rest else ''}"
    return cardinal(year)


def _date(match):
    day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return match.group(0)
    spoken = f"{ordinal(day)} {MONTHS[month - 1]}"
    if year:
        spoken += f" {year_in_words(year)}"
    return spoken


def _time(match):
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return match.group(0)
    # Ein nachfolgendes "Uhr" wurde mitgefangen, damit kein "15 Uhr Uhr" entsteht.
    if minute == 0:
        return f"{cardinal(hour)} Uhr"
    return f"{cardinal(hour)} Uhr {cardinal(minute)}"


def _money(match):
    whole, cents = match.group(1), match.group(2)
    spoken = f"{cardinal(whole)} Euro"
    if cents and int(cents):
        spoken += f" {cardinal(cents)}"
    return spoken


def _percent(match):
    whole, decimals = match.group(1), match.group(2)
    spoken = cardinal(whole)
    if decimals:
        spoken += f" Komma {' '.join(cardinal(d) for d in decimals)}"
    return f"{spoken} Prozent"


def _plain_number(match):
    number = int(match.group(0))
    # Eine allein stehende vierstellige Zahl in diesem Bereich ist fast immer
    # ein Jahr: "1985" gehört als "neunzehnhundert..." gesprochen.
    if 1100 <= number <= 2099:
        return year_in_words(number)
    # Größere Zahlen werden als Wort unverständlich, die bleiben als Ziffern.
    return cardinal(number) if number <= 9999 else match.group(0)


def to_spoken(text):
    """Formt Datum, Uhrzeit, Zahlen und Abkürzungen in gesprochene Sprache um."""
    if not text:
        return ""
    original = text

    # Reihenfolge zählt: Erst die zusammengesetzten Muster, dann einzelne Zahlen.
    text = re.sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", _date, text)
    text = re.sub(r"\b(\d{1,2})\.(\d{1,2})\.(?!\d)()", _date, text)
    text = re.sub(r"\b(\d{1,2}):(\d{2})(?:\s*Uhr)?", _time, text)
    text = re.sub(r"\b(\d{1,6})(?:,(\d{2}))?\s*€", _money, text)
    text = re.sub(r"\b(\d{1,6})(?:,(\d{1,2}))?\s*%", _percent, text)

    for pattern, replacement in ABBREVIATIONS.items():
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)

    for acronym, spoken in ACRONYMS.items():
        # Auch in Zusammensetzungen wie "ICS-Datei": der Bindestrich wird zur
        # Sprechpause, sonst verschluckt die Stimme den Übergang.
        text = re.sub(rf"\b{acronym}-(?=\w)", f"{spoken} ", text)
        text = re.sub(rf"\b{acronym}\b", spoken, text)

    # "am 8." ohne Monat -> "am achten"
    text = re.sub(
        r"\b(am|vom|zum|bis)\s+(\d{1,2})\.(?!\d)",
        lambda m: f"{m.group(1)} {ordinal(m.group(2))}",
        text,
    )

    text = re.sub(r"\b\d+\b", _plain_number, text)

    # Zeichen, die eine Sprachausgabe hölzern lesen oder verschlucken.
    text = text.replace("—", ",").replace("–", ",").replace("·", ",")
    text = re.sub(r"\s*:\s*", ", ", text)
    text = re.sub(r",\s*,", ",", text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Entfernte Links oder Klammern hinterlassen ein Komma ohne Fortsetzung.
    text = re.sub(r"[,;]\s*$", ".", text)

    # Ein Datum am Satzende ("... am 31.12.") frisst den Schlusspunkt mit.
    # Ohne ihn fehlt der Stimme die Schlusskadenz.
    if original.rstrip()[-1:] in ".!?" and text[-1:] not in ".!?":
        text += original.rstrip()[-1]
    return text
