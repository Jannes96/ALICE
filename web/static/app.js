const state = {
  mode: "idle",
  phase: 0,
  chats: [],
  activeChatId: null,
  messages: [],
  speechCurve: [],
  speechStartedAt: 0,
  speechDurationMs: 0,
  speechLevel: 0,
  speechTimeout: null,
  audioPending: false,
  modelRoute: null,
};

let currentAudio = null;

const CHAT_STORAGE_KEY = "alice.chats.v1";
const ACTIVE_CHAT_STORAGE_KEY = "alice.activeChatId.v1";

const views = {
  visualizer: document.querySelector("#visualizerView"),
  chat: document.querySelector("#chatView"),
  memories: document.querySelector("#memoriesView"),
  settings: document.querySelector("#settingsView"),
};

const visualizerCanvases = [
  document.querySelector("#visualizerCanvas"),
  document.querySelector("#miniVisualizerCanvas"),
].filter(Boolean);
const visualizerPanel = document.querySelector(".visualizer-panel");
const navButtons = document.querySelectorAll(".nav-button");
const aliceState = document.querySelector("#aliceState");
const providerStatus = document.querySelector("#providerStatus");
const promptForm = document.querySelector("#promptForm");
const promptInput = document.querySelector("#promptInput");
const voiceButton = document.querySelector("#voiceButton");
const sendButton = document.querySelector("#sendButton");
const readAloud = document.querySelector("#readAloud");
const serviceDot = document.querySelector("#serviceDot");
const serviceLabel = document.querySelector("#serviceLabel");
const serviceHint = document.querySelector("#serviceHint");
const toast = document.querySelector("#toast");
let toastTimer = null;
let toastHideTimer = null;
const chatLog = document.querySelector("#chatLog");
const chatSelect = document.querySelector("#chatSelect");
const newChatButton = document.querySelector("#newChatButton");
const renameChatButton = document.querySelector("#renameChatButton");
const clearChatButton = document.querySelector("#clearChatButton");
const deleteChatButton = document.querySelector("#deleteChatButton");
const memoryPageSelect = document.querySelector("#memoryPageSelect");
const memorySubpages = {
  profile: document.querySelector("#memoryProfilePage"),
  reminders: document.querySelector("#memoryRemindersPage"),
  todos: document.querySelector("#memoryTodosPage"),
  appointments: document.querySelector("#memoryAppointmentsPage"),
};
const memoryAddButton = document.querySelector("#memoryAddButton");
const memoryModal = document.querySelector("#memoryModal");
const memoryModalForm = document.querySelector("#memoryModalForm");
const memoryModalTitle = document.querySelector("#memoryModalTitle");
const memoryModalFields = document.querySelector("#memoryModalFields");
const memoryModalClose = document.querySelector("#memoryModalClose");
const memoryModalCancel = document.querySelector("#memoryModalCancel");
const settingsForm = document.querySelector("#settingsForm");
const settingsStatus = document.querySelector("#settingsStatus");
const settingsFields = {
  active_model: document.querySelector("#activeModel"),
  openai_api_key: document.querySelector("#openaiApiKey"),
  gemini_api_key: document.querySelector("#geminiApiKey"),
  fish_api_key: document.querySelector("#fishApiKey"),
  fish_voice_id: document.querySelector("#fishVoiceId"),
  tts_mode: document.querySelector("#ttsMode"),
  openai_model: document.querySelector("#openaiModel"),
  gemini_model: document.querySelector("#geminiModel"),
  ai_provider: document.querySelector("#aiProvider"),
};
const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let recognition = null;
let isRecording = false;
let voiceBaseText = "";

function setupSpeechRecognition() {
  if (!SpeechRecognition || recognition) {
    return;
  }
  recognition = new SpeechRecognition();
  recognition.lang = "de-DE";
  recognition.interimResults = true;
  recognition.continuous = false;

  recognition.addEventListener("start", () => {
    isRecording = true;
    voiceBaseText = promptInput.value.trim();
    voiceButton.classList.add("recording");
    voiceButton.textContent = "Stop";
    providerStatus.textContent = "Höre zu...";
  });

  recognition.addEventListener("result", (event) => {
    let transcript = "";
    for (let index = event.resultIndex; index < event.results.length; index += 1) {
      transcript += event.results[index][0].transcript;
    }
    promptInput.value = voiceBaseText ? `${voiceBaseText} ${transcript}` : transcript;
  });

  recognition.addEventListener("end", () => {
    isRecording = false;
    voiceButton.classList.remove("recording");
    voiceButton.textContent = "Mikrofon";
    providerStatus.textContent = "Bereit";
    promptInput.focus();
  });

  recognition.addEventListener("error", (event) => {
    providerStatus.textContent = `Mikrofon: ${event.error}`;
  });
}

function setActiveModelFromSettings() {
  const provider = settingsFields.ai_provider.value || "auto";
  const openaiModel = settingsFields.openai_model.value || "gpt-5.4-nano";
  const geminiModel = settingsFields.gemini_model.value || "gemini-2.5-flash";
  const activeModel = provider === "gemini" ? `gemini:${geminiModel}` : `openai:${openaiModel}`;
  if (Array.from(settingsFields.active_model.options).some((option) => option.value === activeModel)) {
    settingsFields.active_model.value = activeModel;
  }
}

function applyActiveModelSelection() {
  const [provider, model] = settingsFields.active_model.value.split(":");
  if (provider === "openai") {
    settingsFields.ai_provider.value = "openai";
    settingsFields.openai_model.value = model;
  }
  if (provider === "gemini") {
    settingsFields.ai_provider.value = "gemini";
    settingsFields.gemini_model.value = model;
  }
}

function toggleVoiceInput() {
  setupSpeechRecognition();
  if (!recognition) {
    providerStatus.textContent = "Spracherkennung wird von diesem Browser nicht unterstützt";
    return;
  }
  if (isRecording) {
    recognition.stop();
    return;
  }
  recognition.start();
}

function setMemorySubpage(pageName) {
  Object.entries(memorySubpages).forEach(([key, page]) => {
    page.classList.toggle("active", key === pageName);
  });
}
function setView(name) {
  Object.entries(views).forEach(([key, view]) => {
    view.classList.toggle("active", key === name);
  });
  navButtons.forEach((button) => {
    button.classList.toggle("active", button.dataset.view === name);
  });
  window.requestAnimationFrame(resizeCanvases);
  window.setTimeout(resizeCanvases, 80);
}

function enforceVisualizerSize() {
  if (visualizerPanel) {
    visualizerPanel.style.width = "100%";
    visualizerPanel.style.height = "calc(100vh - 205px)";
    visualizerPanel.style.minHeight = "360px";
    visualizerPanel.style.maxHeight = "calc(100vh - 205px)";
    visualizerPanel.style.flex = "1 1 auto";
  }
  const visualizerCanvas = document.querySelector("#visualizerCanvas");
  if (visualizerCanvas) {
    visualizerCanvas.style.height = "100%";
  }
}

function setMode(mode, label) {
  state.mode = mode;
  aliceState.textContent = label;
  if (mode === "idle" && state.audioPending) {
    providerStatus.textContent = "Stimme wird erzeugt...";
    return;
  }
  providerStatus.textContent = mode === "idle" && state.modelRoute ? formatModelRoute(state.modelRoute) : label;
}

function formatModelRoute(modelRoute) {
  if (!modelRoute) {
    return "";
  }
  if (modelRoute.route === "local") {
    return "Route: lokal";
  }
  return `Route: ${modelRoute.route} · ${modelRoute.provider} · ${modelRoute.model}`;
}

function updateModelRoute(modelRoute) {
  if (!modelRoute) {
    return;
  }
  state.modelRoute = modelRoute;
  if (state.mode === "idle") {
    providerStatus.textContent = formatModelRoute(modelRoute);
  }
}

function stopSpeechCurve() {
  window.clearTimeout(state.speechTimeout);
  state.speechTimeout = null;
  state.speechCurve = [];
  state.speechLevel = 0;
  if (state.mode === "speaking") {
    setMode("idle", "Bereit");
  }
}

function startSpeechCurve(curve, text, durationMs = null) {
  state.speechCurve = Array.isArray(curve) ? curve : [];
  state.speechStartedAt = performance.now();
  state.speechDurationMs = durationMs || Math.min(18000, Math.max(2200, text.length * 85));
  setMode("speaking", "ALICE spricht");
  window.clearTimeout(state.speechTimeout);
  state.speechTimeout = window.setTimeout(stopSpeechCurve, state.speechDurationMs);
}

function cleanSpokenText(text) {
  return text
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[*_`#>\[\]()]/g, "")
    .replace(/[\p{Emoji_Presentation}\p{Extended_Pictographic}]/gu, "")
    .replace(/\s+/g, " ")
    .trim();
}

function speakWithBrowser(text) {
  const spokenText = cleanSpokenText(text);
  if (!("speechSynthesis" in window) || !spokenText) {
    return false;
  }
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(spokenText);
  utterance.lang = "de-DE";
  utterance.rate = 1.02;
  utterance.pitch = 1;
  utterance.volume = 1;
  utterance.addEventListener("end", () => {
    if (state.mode === "speaking") {
      setMode("idle", "Bereit");
    }
  });
  utterance.addEventListener("error", () => {
    if (state.mode === "speaking") {
      setMode("idle", "Bereit");
    }
  });
  window.speechSynthesis.speak(utterance);
  return true;
}

function playFishAudio(url, reply, audioCurve) {
  state.audioPending = false;
  if (currentAudio) {
    currentAudio.pause();
    currentAudio = null;
  }
  const audio = new Audio(url);
  currentAudio = audio;

  audio.addEventListener("loadedmetadata", () => {
    // Die echte Audiolänge ist genauer als die Schätzung aus der Textlänge.
    if (Number.isFinite(audio.duration) && audio.duration > 0) {
      startSpeechCurve(audioCurve, reply, audio.duration * 1000);
    }
  });
  audio.addEventListener("ended", () => {
    currentAudio = null;
    stopSpeechCurve();
  });
  audio.addEventListener("error", () => {
    currentAudio = null;
    stopSpeechCurve();
    speakWithBrowser(reply);
  });

  startSpeechCurve(audioCurve, reply);
  audio.play().catch(() => {
    // Browser blockt die Wiedergabe ohne direkte Nutzeraktion.
    stopSpeechCurve();
    providerStatus.textContent = "Wiedergabe blockiert – Browser-Stimme genutzt";
    speakWithBrowser(reply);
  });
}

function handleSpeech(reply, audioCurve = [], options = {}) {
  if (!readAloud.checked) {
    setMode("idle", "Bereit");
    return;
  }
  if (options.audioPending) {
    // Fish.Audio läuft noch: Kurve erst starten, wenn der Ton wirklich da ist.
    state.audioPending = true;
    providerStatus.textContent = "Stimme wird erzeugt...";
    return;
  }
  startSpeechCurve(audioCurve, reply);
  if (settingsFields.tts_mode.value === "browser") {
    // Der Server liefert eine sprechbare Fassung mit ausgeschriebenen Daten
    // und Zahlen; nur wenn sie fehlt, den Rohtext nehmen.
    if (!speakWithBrowser(options.spokenText || reply)) {
      providerStatus.textContent = "Browser-Stimme nicht verfügbar";
    }
  }
}

function updateSpeechLevel() {
  if (state.mode !== "speaking" || !state.speechCurve.length || !state.speechDurationMs) {
    state.speechLevel *= 0.9;
    return;
  }
  const elapsed = performance.now() - state.speechStartedAt;
  const progress = Math.min(0.999, Math.max(0, elapsed / state.speechDurationMs));
  const index = Math.min(state.speechCurve.length - 1, Math.floor(progress * state.speechCurve.length));
  state.speechLevel = state.speechLevel * 0.35 + state.speechCurve[index] * 0.65;
}

function resizeCanvas(canvas) {
  if (canvas.id === "visualizerCanvas") {
    canvas.style.height = "100%";
  }
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 2 || rect.height < 2) {
    return;
  }
  const ratio = window.devicePixelRatio || 1;
  const ctx = canvas.getContext("2d");
  canvas.width = Math.max(1, Math.floor(rect.width * ratio));
  canvas.height = Math.max(1, Math.floor(rect.height * ratio));
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
}

function resizeCanvases() {
  enforceVisualizerSize();
  visualizerCanvases.forEach((canvas) => {
    if (canvas.offsetParent !== null) {
      resizeCanvas(canvas);
    }
  });
}

function drawVisualizerCanvas(canvas, options = {}) {
  const ctx = canvas.getContext("2d");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (width <= 1 || height <= 1) {
    return;
  }
  const centerX = width / 2;
  const centerY = height / 2;
  const isSpeaking = state.mode === "speaking";
  const isThinking = state.mode === "thinking";
  const scale = options.compact ? 0.62 : 1;
  const amplitude = (isSpeaking ? 26 + state.speechLevel * 130 : isThinking ? 48 : 24) * scale;

  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#0b1220";
  ctx.fillRect(0, 0, width, height);

  const ringColors = ["rgba(20,184,166,.12)", "rgba(94,234,212,.18)", "rgba(56,189,248,.12)"];
  ringColors.forEach((color, index) => {
    const radius = Math.min(width, height) * (0.2 + index * 0.09) + Math.sin(state.phase * 0.7 + index) * 7;
    ctx.beginPath();
    ctx.arc(centerX, centerY, radius, 0, Math.PI * 2);
    ctx.strokeStyle = color;
    ctx.lineWidth = index === 0 ? 2 : 1;
    ctx.stroke();
  });

  const gradient = ctx.createRadialGradient(centerX, centerY, 8, centerX, centerY, Math.min(width, height) * 0.34);
  gradient.addColorStop(0, "rgba(94,234,212,.18)");
  gradient.addColorStop(1, "rgba(94,234,212,0)");
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, width, height);

  const barCount = options.compact ? 28 : 54;
  const gap = width / (barCount + 1);
  for (let index = 0; index < barCount; index += 1) {
    const x = gap * (index + 1);
    const distance = Math.abs((x - centerX) / centerX);
    const envelope = Math.max(0.12, 1 - distance ** 1.8);
    const motion = Math.abs(Math.sin(state.phase * 1.55 + index * 0.46));
    const detail = Math.abs(Math.sin(state.phase * 2.4 - index * 0.18));
    const curveBoost = isSpeaking ? state.speechLevel * (1.2 + Math.sin(index * 0.41 + state.phase) * 0.38) : 0;
    const barHeight = amplitude * envelope * (0.22 + motion * 0.24 + detail * 0.12 + curveBoost);
    ctx.beginPath();
    ctx.moveTo(x, centerY - barHeight);
    ctx.lineTo(x, centerY + barHeight);
    ctx.strokeStyle = isSpeaking ? "rgba(204,251,241,.8)" : "rgba(94,234,212,.46)";
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  const waves = [
    { factor: 1, color: "rgba(153,246,228,.95)", width: options.compact ? 3 : 4 },
    { factor: 0.68, color: "rgba(45,212,191,.62)", width: options.compact ? 2 : 3 },
    { factor: 0.42, color: "rgba(56,189,248,.35)", width: 2 },
  ];

  waves.forEach((wave, waveIndex) => {
    ctx.beginPath();
    for (let x = 0; x <= width; x += 5) {
      const distance = Math.abs((x - centerX) / centerX);
      const envelope = Math.max(0.18, 1 - distance ** 1.9);
      const y =
        centerY +
        Math.sin(
          x * (0.014 + waveIndex * 0.004) + state.phase * (1.2 + waveIndex * 0.2),
        ) *
          amplitude *
          (isSpeaking ? 0.72 + state.speechLevel * 0.9 : 1) *
          wave.factor *
          envelope;
      if (x === 0) {
        ctx.moveTo(x, y);
      } else {
        ctx.lineTo(x, y);
      }
    }
    ctx.strokeStyle = wave.color;
    ctx.lineWidth = wave.width;
    ctx.stroke();
  });

}

function drawVisualizer() {
  updateSpeechLevel();
  visualizerCanvases.forEach((canvas) => {
    drawVisualizerCanvas(canvas, { compact: canvas.id === "miniVisualizerCanvas" });
  });
  state.phase += state.mode === "speaking" ? 0.045 + state.speechLevel * 0.075 : state.mode === "thinking" ? 0.048 : 0.028;
  requestAnimationFrame(drawVisualizer);
}

function createChat(messages = []) {
  const now = new Date().toISOString();
  return {
    id: `chat-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    title: messages.find((message) => message.role === "user")?.text?.slice(0, 34) || "Neuer Chat",
    createdAt: now,
    updatedAt: now,
    messages,
  };
}

function getActiveChat() {
  return state.chats.find((chat) => chat.id === state.activeChatId) || state.chats[0] || null;
}

function saveChats() {
  localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(state.chats));
  if (state.activeChatId) {
    localStorage.setItem(ACTIVE_CHAT_STORAGE_KEY, state.activeChatId);
  }
}

function loadChats() {
  try {
    const chats = JSON.parse(localStorage.getItem(CHAT_STORAGE_KEY) || "[]");
    state.chats = Array.isArray(chats) ? chats.filter((chat) => chat && Array.isArray(chat.messages)) : [];
  } catch {
    state.chats = [];
  }
  state.activeChatId = localStorage.getItem(ACTIVE_CHAT_STORAGE_KEY);
  if (!state.chats.some((chat) => chat.id === state.activeChatId)) {
    state.activeChatId = state.chats[0]?.id || null;
  }
}

function syncActiveMessages() {
  const activeChat = getActiveChat();
  state.messages = activeChat ? activeChat.messages : [];
}

function formatMessageTime(timestamp) {
  if (!timestamp) {
    return "";
  }
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return date.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
}

function renderChatSelect() {
  chatSelect.innerHTML = "";
  state.chats.forEach((chat, index) => {
    const option = document.createElement("option");
    option.value = chat.id;
    option.textContent = chat.title || `Chat ${index + 1}`;
    chatSelect.appendChild(option);
  });
  chatSelect.value = state.activeChatId || "";
}

function touchActiveChat() {
  const activeChat = getActiveChat();
  if (!activeChat) {
    return;
  }
  activeChat.messages = state.messages;
  activeChat.updatedAt = new Date().toISOString();
  const firstUserMessage = activeChat.messages.find((message) => message.role === "user");
  if (firstUserMessage && !activeChat.renamed) {
    activeChat.title = firstUserMessage.text.slice(0, 34) || activeChat.title;
  }
  saveChats();
  renderChatSelect();
}

function addMessage(role, text, timestamp = new Date().toISOString()) {
  state.messages.push({ role, text, timestamp });
  touchActiveChat();
  renderChat();
}

function updateLastAliceMessage(text) {
  const last = state.messages[state.messages.length - 1];
  if (last && last.role === "alice") {
    last.text = text;
  } else {
    state.messages.push({ role: "alice", text, timestamp: new Date().toISOString() });
  }
  touchActiveChat();
  renderChat();
}

function renderChat() {
  chatLog.innerHTML = "";
  state.messages.forEach((message) => {
    const item = document.createElement("article");
    item.className = `message ${message.role}`;
    const meta = document.createElement("span");
    meta.className = "message-meta";
    const sender = message.role === "user" ? "Du" : "ALICE";
    meta.textContent = `${sender}${formatMessageTime(message.timestamp) ? ` · ${formatMessageTime(message.timestamp)}` : ""}`;
    const text = document.createElement("span");
    text.className = "message-text";
    text.textContent = message.text;
    item.appendChild(meta);
    item.appendChild(text);
    chatLog.appendChild(item);
  });
  chatLog.scrollTop = chatLog.scrollHeight;
}

function createNewChat() {
  const chat = createChat([]);
  state.chats.unshift(chat);
  state.activeChatId = chat.id;
  syncActiveMessages();
  saveChats();
  renderChatSelect();
  renderChat();
}

function clearActiveChat() {
  const activeChat = getActiveChat();
  if (!activeChat || !activeChat.messages.length) {
    return;
  }
  activeChat.messages = [];
  activeChat.title = "Leerer Chat";
  activeChat.updatedAt = new Date().toISOString();
  syncActiveMessages();
  saveChats();
  renderChatSelect();
  renderChat();
}

function renameActiveChat() {
  const activeChat = getActiveChat();
  if (!activeChat) {
    return;
  }
  const title = window.prompt("Neuer Chatname:", activeChat.title || "Chat");
  if (title === null) {
    return;
  }
  const trimmedTitle = title.trim();
  if (!trimmedTitle) {
    return;
  }
  activeChat.title = trimmedTitle.slice(0, 80);
  activeChat.renamed = true;
  activeChat.updatedAt = new Date().toISOString();
  saveChats();
  renderChatSelect();
}

function deleteActiveChat() {
  const activeChat = getActiveChat();
  if (!activeChat) {
    return;
  }
  const shouldDelete = window.confirm(`Chat "${activeChat.title || "Chat"}" wirklich löschen?`);
  if (!shouldDelete) {
    return;
  }
  state.chats = state.chats.filter((chat) => chat.id !== activeChat.id);
  if (!state.chats.length) {
    const replacement = createChat([]);
    state.chats = [replacement];
    state.activeChatId = replacement.id;
  } else {
    state.activeChatId = state.chats[0].id;
  }
  syncActiveMessages();
  saveChats();
  renderChatSelect();
  renderChat();
}

function renderList(targetId, items, formatter, actions = null) {
  const target = document.querySelector(targetId);
  target.innerHTML = "";
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Keine Einträge.";
    target.appendChild(empty);
    return;
  }
  items.forEach((item) => {
    const node = document.createElement("div");
    node.className = "memory-item";
    if (item && item.done) {
      node.classList.add("done");
    }
    const text = document.createElement("span");
    text.textContent = formatter(item);
    node.appendChild(text);
    if (actions) {
      const actionGroup = document.createElement("div");
      actionGroup.className = "memory-actions-inline";
      actions(item).forEach((action) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = action.label;
        button.addEventListener("click", action.onClick);
        actionGroup.appendChild(button);
      });
      node.appendChild(actionGroup);
    }
    target.appendChild(node);
  });
}

async function loadState() {
  const response = await fetch("/api/state");
  const data = await response.json();
  renderState(data);
}

async function loadSettings() {
  const response = await fetch("/api/settings");
  if (!response.ok) {
    return;
  }
  const data = await response.json();
  Object.entries(settingsFields).forEach(([key, field]) => {
    if (key === "active_model") {
      return;
    }
    const value = data[key] || "";
    if (field.tagName === "SELECT" && value && !Array.from(field.options).some((option) => option.value === value)) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      field.appendChild(option);
    }
    field.value = value;
  });
  setActiveModelFromSettings();
}

function renderState(data) {
  if (!state.chats.length) {
    const initialMessages = data.history.map((item) => ({
      role: item.role === "user" ? "user" : "alice",
      text: item.content,
      timestamp: item.timestamp || new Date().toISOString(),
    }));
    const initialChat = createChat(initialMessages);
    initialChat.title = initialMessages.find((message) => message.role === "user")?.text?.slice(0, 34) || "Chat 1";
    state.chats = [initialChat];
    state.activeChatId = initialChat.id;
    saveChats();
  }
  syncActiveMessages();
  renderChatSelect();
  renderChat();

  const prefs = Object.entries(data.prefs || {}).filter(
    ([key]) => !["appointments", "todos", "reminders"].includes(key),
  );
  renderList("#profileList", prefs, ([key, value]) => `${key}: ${value}`, ([key]) => [
    { label: "Löschen", onClick: () => deleteProfileInfo(key) },
  ]);
  renderList("#reminderList", data.reminders || [], (item) => item, (item) => [
    { label: "Löschen", onClick: () => deleteMemoryItem("reminders", data.reminders.indexOf(item)) },
  ]);
  renderList("#appointmentList", data.appointments || [], (item) => {
    const note = item.note ? ` (${item.note})` : "";
    return `${item.date} - ${item.title}${note}`;
  }, (item) => [
    { label: "Löschen", onClick: () => deleteMemoryItem("appointments", data.appointments.indexOf(item)) },
  ]);
  renderList("#todoList", data.todos || [], (item) => {
    const date = item.date ? ` am ${item.date}` : "";
    const note = item.note ? ` (${item.note})` : "";
    return `${item.title} - ${item.done ? "erledigt" : "offen"}${date}${note}`;
  }, (item) => [
    { label: item.done ? "Öffnen" : "Erledigt", onClick: () => toggleTodo(data.todos.indexOf(item)) },
    { label: "Löschen", onClick: () => deleteMemoryItem("todos", data.todos.indexOf(item)) },
  ]);
}

async function mutateMemory(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "Memory konnte nicht geändert werden.");
  }
  renderState(data);
}

async function deleteMemoryItem(type, index) {
  if (index < 0) {
    return;
  }
  await mutateMemory(`/api/${type}/${index}`, { method: "DELETE" });
}

async function toggleTodo(index) {
  if (index < 0) {
    return;
  }
  await mutateMemory(`/api/todos/${index}/toggle`, { method: "PATCH" });
}

async function deleteProfileInfo(key) {
  await mutateMemory(`/api/profile-info/${encodeURIComponent(key)}`, { method: "DELETE" });
}

async function sendMessage(message) {
  if (!getActiveChat()) {
    createNewChat();
  }
  addMessage("user", message);
  updateLastAliceMessage("");
  setMode("thinking", "ALICE denkt");
  sendButton.disabled = true;
  try {
    try {
      await streamMessage(message);
    } catch (streamError) {
      console.warn("Streaming fehlgeschlagen, nutze normalen Chat.", streamError);
      await sendMessageWithoutStreaming(message);
    }
  } catch (error) {
    updateLastAliceMessage(`Fehler: ${error.message}`);
    setMode("idle", "Bereit");
  } finally {
    if (state.mode === "thinking") {
      setMode("idle", "Bereit");
    }
    sendButton.disabled = false;
    promptInput.focus();
  }
}

async function sendMessageWithoutStreaming(message) {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      read_aloud: readAloud.checked,
      tts_mode: settingsFields.tts_mode.value || "browser",
    }),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "Anfrage fehlgeschlagen.");
  }
  updateLastAliceMessage(data.reply);
  updateModelRoute(data.model_route);
  if (data.audio_url && readAloud.checked) {
    playFishAudio(data.audio_url, data.reply, data.audio_curve || []);
  } else {
    handleSpeech(data.reply, data.audio_curve || [], { spokenText: data.spoken_text });
  }
  if (data.state) {
    renderState(data.state);
  }
}

function streamMessage(message) {
  return new Promise((resolve, reject) => {
    const url = `/api/chat/stream?message=${encodeURIComponent(message)}&read_aloud=${readAloud.checked ? "true" : "false"}&tts_mode=${encodeURIComponent(settingsFields.tts_mode.value || "browser")}`;
    const source = new EventSource(url);
    let streamedText = "";
    let settled = false;
    let closed = false;
    let pendingReply = "";
    let pendingCurve = [];
    const timeout = window.setTimeout(() => {
      finish(() => reject(new Error("ALICE hat zu lange keine Antwort geliefert.")));
    }, 120000);

    function closeSource() {
      if (closed) {
        return;
      }
      closed = true;
      window.clearTimeout(timeout);
      source.close();
    }

    // Löst das Promise auf (Eingabe wieder frei), ohne die Verbindung zu kappen –
    // über die kommt danach noch das fertige Fish-Audio.
    function settle(callback) {
      if (settled) {
        return;
      }
      settled = true;
      callback();
    }

    function finish(callback) {
      closeSource();
      settle(callback);
    }

    source.addEventListener("status", () => {
      providerStatus.textContent = "Streaming verbunden...";
    });

    source.addEventListener("delta", (event) => {
      if (settled) {
        return;
      }
      const data = JSON.parse(event.data);
      streamedText += data.text || "";
      updateLastAliceMessage(streamedText);
    });

    source.addEventListener("done", (event) => {
      if (settled) {
        return;
      }
      const data = JSON.parse(event.data);
      pendingReply = data.reply || streamedText;
      pendingCurve = data.audio_curve || [];
      updateLastAliceMessage(pendingReply);
      updateModelRoute(data.model_route);
      handleSpeech(pendingReply, pendingCurve, {
        audioPending: data.audio_pending,
        spokenText: data.spoken_text,
      });
      if (data.state) {
        renderState(data.state);
      }
      if (!data.audio_pending) {
        closeSource();
      }
      settle(resolve);
    });

    source.addEventListener("audio", (event) => {
      const data = JSON.parse(event.data);
      if (data.url && readAloud.checked) {
        playFishAudio(data.url, pendingReply, pendingCurve);
      }
      closeSource();
    });

    source.addEventListener("audio_error", () => {
      state.audioPending = false;
      providerStatus.textContent = "Fish.Audio fehlgeschlagen – Browser-Stimme genutzt";
      if (readAloud.checked) {
        startSpeechCurve(pendingCurve, pendingReply);
        speakWithBrowser(pendingReply);
      }
      closeSource();
    });

    source.addEventListener("end", () => {
      closeSource();
    });

    source.addEventListener("server_error", (event) => {
      const data = JSON.parse(event.data);
      finish(() => reject(new Error(data.message || "Streaming fehlgeschlagen.")));
    });

    source.addEventListener("error", () => {
      // Nach "done" ist ein Verbindungsende normal und darf nichts mehr auslösen.
      if (closed) {
        return;
      }
      if (state.audioPending) {
        // Text war schon da, nur die Stimme kam nicht mehr: nicht als Fehler zeigen.
        state.audioPending = false;
        closeSource();
        setMode("idle", "Bereit");
        return;
      }
      finish(() => reject(new Error("Verbindung zum Streaming-Endpunkt fehlgeschlagen.")));
    });
  });
}

promptForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = promptInput.value.trim();
  if (!message) {
    return;
  }
  promptInput.value = "";
  sendMessage(message);
});

chatSelect.addEventListener("change", () => {
  state.activeChatId = chatSelect.value;
  syncActiveMessages();
  saveChats();
  renderChat();
});

const exportCalendarButton = document.querySelector("#exportCalendarButton");
const calendarExportStatus = document.querySelector("#calendarExportStatus");
let calendarExportTimer = null;

exportCalendarButton.addEventListener("click", async () => {
  exportCalendarButton.disabled = true;
  calendarExportStatus.textContent = "Exportiere...";
  try {
    const response = await fetch("/api/calendar/open", { method: "POST" });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Export fehlgeschlagen.");
    }
    if (data.mode === "direct") {
      const skipped = data.total - data.count;
      calendarExportStatus.textContent =
        `${data.count} Termine in den Kalender "ALICE" eingetragen.` +
        (skipped > 0 ? ` ${skipped} ohne gültiges Datum übersprungen.` : "");
    } else {
      calendarExportStatus.textContent = "Kalender-App geöffnet – Import dort bestätigen.";
    }
  } catch (error) {
    calendarExportStatus.textContent = error.message;
  } finally {
    exportCalendarButton.disabled = false;
    clearTimeout(calendarExportTimer);
    calendarExportTimer = setTimeout(() => {
      calendarExportStatus.textContent = "";
    }, 6000);
  }
});

newChatButton.addEventListener("click", createNewChat);
renameChatButton.addEventListener("click", renameActiveChat);
clearChatButton.addEventListener("click", clearActiveChat);
deleteChatButton.addEventListener("click", deleteActiveChat);

memoryPageSelect.addEventListener("change", () => {
  setMemorySubpage(memoryPageSelect.value);
});

function modalInput(name, placeholder, value = "") {
  return `<input name="${name}" type="text" placeholder="${placeholder}" value="${value.replaceAll('"', "&quot;")}" />`;
}

function openMemoryModal() {
  const page = memoryPageSelect.value;
  const titles = {
    profile: "Profilinfo erfassen",
    reminders: "Erinnerung erfassen",
    todos: "To-do erfassen",
    appointments: "Termin erfassen",
  };
  memoryModalTitle.textContent = titles[page];
  if (page === "profile") {
    memoryModalFields.innerHTML = [
      modalInput("key", "Info, z.B. Wohnort"),
      modalInput("value", "Wert"),
    ].join("");
  }
  if (page === "reminders") {
    memoryModalFields.innerHTML = modalInput("text", "Neue Erinnerung");
  }
  if (page === "todos") {
    memoryModalFields.innerHTML = [
      modalInput("title", "Aufgabe"),
      modalInput("date", "Datum optional"),
      modalInput("note", "Notiz optional"),
    ].join("");
  }
  if (page === "appointments") {
    memoryModalFields.innerHTML = [
      modalInput("title", "Titel"),
      modalInput("date", "Datum, z.B. 22.06.2026 09:00"),
      modalInput("note", "Notiz optional"),
    ].join("");
  }
  memoryModal.classList.add("open");
  memoryModal.setAttribute("aria-hidden", "false");
  memoryModalFields.querySelector("input")?.focus();
}

function closeMemoryModal() {
  memoryModal.classList.remove("open");
  memoryModal.setAttribute("aria-hidden", "true");
  memoryModalFields.innerHTML = "";
}

memoryAddButton.addEventListener("click", openMemoryModal);
memoryModalClose.addEventListener("click", closeMemoryModal);
memoryModalCancel.addEventListener("click", closeMemoryModal);
memoryModal.addEventListener("click", (event) => {
  if (event.target === memoryModal) {
    closeMemoryModal();
  }
});

memoryModalForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const page = memoryPageSelect.value;
  const formData = new FormData(memoryModalForm);
  if (page === "profile") {
    const key = String(formData.get("key") || "").trim();
    const value = String(formData.get("value") || "").trim();
    if (!key || !value) return;
    await mutateMemory("/api/profile-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value }),
    });
  }
  if (page === "reminders") {
    const text = String(formData.get("text") || "").trim();
    if (!text) return;
    await mutateMemory("/api/reminders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
  }
  if (page === "todos") {
    const title = String(formData.get("title") || "").trim();
    if (!title) return;
    await mutateMemory("/api/todos", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title,
        date: String(formData.get("date") || "").trim(),
        note: String(formData.get("note") || "").trim(),
      }),
    });
  }
  if (page === "appointments") {
    const title = String(formData.get("title") || "").trim();
    const date = String(formData.get("date") || "").trim();
    if (!title || !date) return;
    await mutateMemory("/api/appointments", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title,
        date,
        note: String(formData.get("note") || "").trim(),
      }),
    });
  }
  closeMemoryModal();
});

voiceButton.addEventListener("click", toggleVoiceInput);
if (!SpeechRecognition) {
  voiceButton.disabled = true;
  voiceButton.title = "Spracherkennung wird von diesem Browser nicht unterstützt.";
}
settingsFields.active_model.addEventListener("change", applyActiveModelSelection);
settingsFields.ai_provider.addEventListener("change", setActiveModelFromSettings);
settingsFields.openai_model.addEventListener("change", setActiveModelFromSettings);
settingsFields.gemini_model.addEventListener("change", setActiveModelFromSettings);

settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  settingsStatus.textContent = "Speichere...";
  const payload = {};
  applyActiveModelSelection();
  Object.entries(settingsFields).forEach(([key, field]) => {
    if (key === "active_model") {
      return;
    }
    const value = field.value.trim();
    payload[key] = value.includes("•") ? "" : value;
  });
  try {
    const response = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Settings konnten nicht gespeichert werden.");
    }
    Object.entries(settingsFields).forEach(([key, field]) => {
      if (key === "active_model") {
        return;
      }
      const value = data[key] || "";
      if (field.tagName === "SELECT" && value && !Array.from(field.options).some((option) => option.value === value)) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = value;
        field.appendChild(option);
      }
      field.value = value;
    });
    setActiveModelFromSettings();
    settingsStatus.textContent = "Gespeichert. ALICE nutzt die neuen Keys ab sofort.";
  } catch (error) {
    settingsStatus.textContent = `Fehler: ${error.message}`;
  }
});

function showToast(message, detail = "", tone = "ok", ms = 5000) {
  // Beide Timer stoppen: der Aufräum-Timer des vorherigen Toasts würde den
  // neuen sonst mitten im Einblenden wieder verstecken.
  window.clearTimeout(toastTimer);
  window.clearTimeout(toastHideTimer);
  toast.textContent = message;
  if (detail) {
    const line = document.createElement("span");
    line.className = "toast-detail";
    line.textContent = detail;
    toast.appendChild(line);
  }
  toast.dataset.tone = tone;
  toast.hidden = false;
  // Kurz warten, damit der Übergang greift. Bewusst kein requestAnimationFrame:
  // das läuft in einem Hintergrund-Tab nicht und die Meldung bliebe unsichtbar.
  window.setTimeout(() => {
    toast.dataset.visible = "true";
  }, 20);
  toastTimer = window.setTimeout(() => {
    toast.dataset.visible = "false";
    toastHideTimer = window.setTimeout(() => {
      toast.hidden = true;
    }, 200);
  }, ms);
}

// Reine Anzeige: gesteuert wird ALICE über die Menüleiste oder das Terminal.
function renderServiceStatus(status) {
  if (!status.service_running) {
    serviceDot.dataset.state = "off";
    serviceLabel.textContent = "Dienst aus";
    serviceHint.textContent = "Starten mit: python3 alice_ctl.py start";
    return;
  }

  serviceDot.dataset.state = status.voice_running ? "on" : "partial";
  serviceLabel.textContent = status.voice_running ? "Hört zu" : "Dienst läuft";

  const parts = [];
  if (status.pending_alerts) {
    parts.push(
      status.next_alert
        ? `Nächste Erinnerung: ${status.next_alert} (${status.next_alert_text})`
        : `${status.pending_alerts} Erinnerungen geplant`
    );
  } else {
    parts.push("Keine Erinnerungen geplant");
  }
  if (status.voice_running) {
    parts.push(`Mikrofon: ${status.microphone}`);
  } else if (status.voice_error) {
    parts.push(status.voice_error);
  }
  serviceHint.textContent = parts.join(" · ");
}

async function loadServiceStatus() {
  try {
    const response = await fetch("/api/assistant/status");
    renderServiceStatus(await response.json());
  } catch (error) {
    renderServiceStatus({ service_running: false });
  }
}

navButtons.forEach((button) => {
  button.addEventListener("click", () => setView(button.dataset.view));
});

window.addEventListener("resize", resizeCanvases);
resizeCanvases();
enforceVisualizerSize();
drawVisualizer();
loadChats();
loadState();
loadSettings();
loadServiceStatus();
// Der Dienst kann auch von außen umgeschaltet werden (CLI), deshalb nachziehen.
window.setInterval(loadServiceStatus, 15000);
setMemorySubpage(memoryPageSelect.value);
