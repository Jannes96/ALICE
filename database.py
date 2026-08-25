import json
import os
import uuid
from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional


DEFAULT_MEMORY = {"history": [], "prefs": {}}


def load_memory(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        return deepcopy(DEFAULT_MEMORY)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return deepcopy(DEFAULT_MEMORY)
        data.setdefault("history", [])
        data.setdefault("prefs", {})
        return data
    except Exception:
        return deepcopy(DEFAULT_MEMORY)


def save_memory(path: str, memory: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=2)


def append_message(memory: Dict[str, Any], role: str, content: str, max_items: int) -> None:
    history: List[Dict[str, str]] = memory.get("history", [])
    history.append({"role": role, "content": content, "timestamp": datetime.now().isoformat(timespec="seconds")})
    if len(history) > max_items:
        memory["history"] = history[-max_items:]
    else:
        memory["history"] = history


def set_pref(memory: Dict[str, Any], key: str, value: Any) -> None:
    prefs = memory.get("prefs", {})
    prefs[key] = value
    memory["prefs"] = prefs


def get_prefs(memory: Dict[str, Any]) -> Dict[str, Any]:
    return memory.get("prefs", {})


def get_appointments(memory: Dict[str, Any]) -> List[Dict[str, str]]:
    prefs = memory.get("prefs", {})
    appointments = prefs.get("appointments", [])
    if not isinstance(appointments, list):
        return []
    return appointments


def get_todos(memory: Dict[str, Any]) -> List[Dict[str, str]]:
    prefs = memory.get("prefs", {})
    todos = prefs.get("todos", [])
    if not isinstance(todos, list):
        return []
    return todos


def get_reminders(memory: Dict[str, Any]) -> List[str]:
    prefs = memory.get("prefs", {})
    reminders = prefs.get("reminders", [])
    if not isinstance(reminders, list):
        return []
    return reminders


def add_appointment(memory: Dict[str, Any], title: str, date: str, note: str = "") -> None:
    prefs = memory.get("prefs", {})
    appointments = prefs.get("appointments", [])
    appointments.append({"title": title, "date": date, "note": note})
    prefs["appointments"] = appointments
    memory["prefs"] = prefs


def add_todo(memory: Dict[str, Any], title: str, date: str = "", note: str = "") -> None:
    prefs = memory.get("prefs", {})
    todos = prefs.get("todos", [])
    todos.append({"title": title, "date": date, "note": note, "done": False})
    prefs["todos"] = todos
    memory["prefs"] = prefs


def add_reminder(memory: Dict[str, Any], text: str) -> None:
    prefs = memory.get("prefs", {})
    reminders = prefs.get("reminders", [])
    reminders.append(text)
    prefs["reminders"] = reminders
    memory["prefs"] = prefs


def delete_todo(memory: Dict[str, Any], index: int) -> bool:
    todos = get_todos(memory)
    if index < 0 or index >= len(todos):
        return False
    todos.pop(index)
    memory["prefs"]["todos"] = todos
    return True


def delete_appointment(memory: Dict[str, Any], index: int) -> bool:
    appointments = get_appointments(memory)
    if index < 0 or index >= len(appointments):
        return False
    appointments.pop(index)
    memory["prefs"]["appointments"] = appointments
    return True


def delete_reminder(memory: Dict[str, Any], index: int) -> bool:
    reminders = get_reminders(memory)
    if index < 0 or index >= len(reminders):
        return False
    reminders.pop(index)
    memory["prefs"]["reminders"] = reminders
    return True


def set_todo_done(memory: Dict[str, Any], index: int, done: bool = True) -> bool:
    todos = get_todos(memory)
    if index < 0 or index >= len(todos):
        return False
    todos[index]["done"] = done
    memory["prefs"]["todos"] = todos
    return True


# Alerts sind zeitgesteuerte Erinnerungen: anders als die Freitext-Erinnerungen
# in "reminders" haben sie eine Fälligkeit und werden vom Hintergrunddienst
# genau einmal ausgelöst.
def get_alerts(memory: Dict[str, Any]) -> List[Dict[str, Any]]:
    prefs = memory.get("prefs", {})
    alerts = prefs.get("alerts", [])
    if not isinstance(alerts, list):
        return []
    return alerts


def add_alert(
    memory: Dict[str, Any],
    text: str,
    due: str,
    source: str = "manual",
) -> Dict[str, Any]:
    prefs = memory.get("prefs", {})
    alerts = prefs.get("alerts", [])
    alert = {
        "id": uuid.uuid4().hex[:8],
        "text": text,
        "due": due,
        "source": source,
        "fired": False,
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    alerts.append(alert)
    prefs["alerts"] = alerts
    memory["prefs"] = prefs
    return alert


def delete_alert(memory: Dict[str, Any], index: int) -> bool:
    alerts = get_alerts(memory)
    if index < 0 or index >= len(alerts):
        return False
    alerts.pop(index)
    memory["prefs"]["alerts"] = alerts
    return True


def find_alert(memory: Dict[str, Any], alert_id: str) -> Optional[Dict[str, Any]]:
    for alert in get_alerts(memory):
        if alert.get("id") == alert_id:
            return alert
    return None


def mark_alert_fired(memory: Dict[str, Any], alert_id: str) -> bool:
    alert = find_alert(memory, alert_id)
    if alert is None:
        return False
    alert["fired"] = True
    alert["fired_at"] = datetime.now().isoformat(timespec="seconds")
    return True
