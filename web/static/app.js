// ALICE — Terminassistentin. Zwei Spalten: Termine links, Chat rechts.

const el = (id) => document.querySelector(id);

const serviceDot = el("#serviceDot");
const serviceLabel = el("#serviceLabel");
const hint = el("#hint");
const appointmentList = el("#appointmentList");
const alertList = el("#alertList");
const chatLog = el("#chatLog");
const chatForm = el("#chatForm");
const chatInput = el("#chatInput");
const sendButton = el("#sendButton");
const toast = el("#toast");

let toastTimer = null;
let toastHideTimer = null;

// --- Rückmeldungen -------------------------------------------------------

function showToast(message, tone = "ok") {
  window.clearTimeout(toastTimer);
  window.clearTimeout(toastHideTimer);
  toast.textContent = message;
  toast.dataset.tone = tone;
  toast.hidden = false;
  // Kein requestAnimationFrame: läuft im Hintergrund-Tab nicht.
  window.setTimeout(() => {
    toast.dataset.visible = "true";
  }, 20);
  toastTimer = window.setTimeout(() => {
    toast.dataset.visible = "false";
    toastHideTimer = window.setTimeout(() => {
      toast.hidden = true;
    }, 200);
  }, 4000);
}

// --- Termine -------------------------------------------------------------

function renderAppointments(appointments) {
  appointmentList.innerHTML = "";
  if (!appointments.length) {
    appointmentList.innerHTML = '<p class="empty">Noch keine Termine.</p>';
    return;
  }
  appointments.forEach((appointment, index) => {
    const row = document.createElement("div");
    row.className = "row";
    const text = document.createElement("div");
    text.innerHTML =
      `<strong>${escapeHtml(appointment.title || "")}</strong>` +
      `<span class="when">${escapeHtml(appointment.date || "")}</span>` +
      (appointment.note ? `<span class="note">${escapeHtml(appointment.note)}</span>` : "");
    const remove = document.createElement("button");
    remove.className = "icon";
    remove.title = "Termin löschen";
    remove.textContent = "×";
    remove.addEventListener("click", () => deleteAppointment(index, appointment.title));
    row.append(text, remove);
    appointmentList.append(row);
  });
}

function renderAlerts(alerts) {
  const offen = alerts.filter((alert) => !alert.fired);
  alertList.innerHTML = "";
  if (!offen.length) {
    alertList.innerHTML = '<p class="empty">Keine Erinnerung geplant.</p>';
    return;
  }
  offen.forEach((alert) => {
    const row = document.createElement("div");
    row.className = "row";
    row.innerHTML =
      `<div><strong>${escapeHtml(alert.text || "")}</strong>` +
      `<span class="when">${escapeHtml(alert.due || "")}</span></div>`;
    alertList.append(row);
  });
}

async function loadState() {
  try {
    const data = await fetch("/api/state").then((r) => r.json());
    renderAppointments(data.appointments || []);
    renderAlerts(data.alerts || []);
  } catch (error) {
    showToast("Zustand nicht abrufbar.", "error");
  }
}

async function deleteAppointment(index, title) {
  if (!window.confirm(`Termin „${title}" löschen?`)) {
    return;
  }
  const response = await fetch(`/api/appointments/${index}`, { method: "DELETE" });
  if (!response.ok) {
    showToast("Löschen fehlgeschlagen.", "error");
    return;
  }
  const data = await response.json();
  renderAppointments(data.appointments || []);
  renderAlerts(data.alerts || []);
  showToast("Termin gelöscht.");
}

// --- Chat ----------------------------------------------------------------

function addMessage(who, text) {
  const line = document.createElement("div");
  line.className = `msg ${who}`;
  line.textContent = text;
  chatLog.append(line);
  chatLog.scrollTop = chatLog.scrollHeight;
  return line;
}

async function send(message) {
  addMessage("user", message);
  const antwort = addMessage("alice", "…");
  sendButton.disabled = true;
  try {
    // Antwort streamt Wort für Wort herein.
    await new Promise((resolve, reject) => {
      const quelle = new EventSource(`/api/chat/stream?message=${encodeURIComponent(message)}`);
      let text = "";
      let fertig = false;
      const schliessen = () => {
        if (!fertig) {
          fertig = true;
          quelle.close();
        }
      };
      quelle.addEventListener("delta", (event) => {
        text += JSON.parse(event.data).text || "";
        antwort.textContent = text;
        chatLog.scrollTop = chatLog.scrollHeight;
      });
      quelle.addEventListener("done", (event) => {
        const data = JSON.parse(event.data);
        antwort.textContent = data.reply || text;
        if (data.state) {
          renderAppointments(data.state.appointments || []);
          renderAlerts(data.state.alerts || []);
        }
        schliessen();
        resolve();
      });
      quelle.addEventListener("server_error", (event) => {
        schliessen();
        reject(new Error(JSON.parse(event.data).message || "Fehler"));
      });
      quelle.addEventListener("error", () => {
        if (fertig) return;
        schliessen();
        reject(new Error("Verbindung abgebrochen."));
      });
    });
  } catch (error) {
    antwort.textContent = `Fehler: ${error.message}`;
  } finally {
    sendButton.disabled = false;
    chatInput.focus();
  }
}

chatForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = chatInput.value.trim();
  if (!message) return;
  chatInput.value = "";
  send(message);
});

el("#clearChat").addEventListener("click", () => {
  chatLog.innerHTML = "";
});

// --- Termin anlegen ------------------------------------------------------

const appointmentDialog = el("#appointmentDialog");
el("#addAppointment").addEventListener("click", () => appointmentDialog.showModal());

el("#appointmentForm").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "save") return;
  event.preventDefault();
  const body = {
    title: el("#apTitle").value.trim(),
    date: el("#apDate").value.trim(),
    note: el("#apNote").value.trim(),
  };
  const response = await fetch("/api/appointments", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    showToast("Termin konnte nicht gespeichert werden.", "error");
    return;
  }
  const data = await response.json();
  renderAppointments(data.appointments || []);
  renderAlerts(data.alerts || []);
  appointmentDialog.close();
  el("#appointmentForm").reset();
  showToast("Termin gespeichert.");
});

// --- Kalender ------------------------------------------------------------

el("#exportCalendar").addEventListener("click", async () => {
  const status = el("#exportStatus");
  status.textContent = "Übertrage…";
  try {
    const response = await fetch("/api/calendar/open", { method: "POST" });
    const data = await response.json();
    status.textContent = response.ok ? data.message || "Übertragen." : data.detail || "Fehlgeschlagen.";
  } catch (error) {
    status.textContent = error.message;
  }
});

// --- Einstellungen -------------------------------------------------------

const settingsDialog = el("#settingsDialog");
el("#openSettings").addEventListener("click", async () => {
  const data = await fetch("/api/settings").then((r) => r.json());
  el("#openaiApiKey").value = data.openai_api_key || "";
  el("#openaiModel").value = data.openai_model || "gpt-5.4-nano";
  settingsDialog.showModal();
});

el("#settingsForm").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "save") return;
  event.preventDefault();
  const response = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      openai_api_key: el("#openaiApiKey").value,
      openai_model: el("#openaiModel").value,
    }),
  });
  el("#settingsStatus").textContent = response.ok ? "Gespeichert." : "Fehlgeschlagen.";
  if (response.ok) {
    window.setTimeout(() => settingsDialog.close(), 600);
  }
});

// --- Dienststatus --------------------------------------------------------

async function loadServiceStatus() {
  let status;
  try {
    status = await fetch("/api/assistant/status").then((r) => r.json());
  } catch (error) {
    status = { service_running: false };
  }
  if (!status.service_running) {
    serviceDot.dataset.state = "off";
    serviceLabel.textContent = "Dienst aus";
    hint.textContent = "Starten mit: python3 alice_ctl.py start";
    return;
  }
  serviceDot.dataset.state = status.reminders_running ? "on" : "partial";
  serviceLabel.textContent = status.reminders_running ? "Erinnert dich" : "Läuft";
  hint.textContent = status.next_alert
    ? `Nächste Erinnerung: ${status.next_alert} — ${status.next_alert_text}`
    : "Keine Erinnerung geplant";
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = value;
  return div.innerHTML;
}

loadState();
loadServiceStatus();
window.setInterval(loadServiceStatus, 15000);
window.setInterval(loadState, 30000);
chatInput.focus();
