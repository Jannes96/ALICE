import os
import math
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext

from brain import AliceBrain


FONT_FAMILY = "Avenir Next"
COLORS = {
    "app_bg": "#0a0f1c",
    "sidebar": "#0f172a",
    "surface": "#111827",
    "surface_alt": "#162033",
    "border": "#253047",
    "primary": "#14b8a6",
    "primary_soft": "#5eead4",
    "text": "#f8fafc",
    "muted": "#94a3b8",
    "button": "#1e293b",
    "button_active": "#0f766e",
}


class AliceApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ALICE")
        self.geometry("860x680")
        self.minsize(720, 560)
        self.configure(bg=COLORS["app_bg"])
        self.option_add("*Font", (FONT_FAMILY, 12))
        self.option_add("*Button.Background", COLORS["button"])
        self.option_add("*Button.Foreground", COLORS["text"])
        self.option_add("*Button.ActiveBackground", COLORS["button_active"])
        self.option_add("*Button.ActiveForeground", COLORS["text"])
        self.option_add("*Button.Relief", tk.FLAT)

        gemini_api_key = os.getenv("GEMINI_API_KEY")
        openai_api_key = os.getenv("OPENAI_API_KEY")
        if not gemini_api_key and not openai_api_key:
            messagebox.showerror(
                "API Key fehlt",
                "Bitte setze OPENAI_API_KEY oder GEMINI_API_KEY.\n"
                "Beispiel (Terminal):\n"
                "export OPENAI_API_KEY='DEIN_KEY'",
            )
            self.destroy()
            return

        self.brain = AliceBrain(
            gemini_api_key=gemini_api_key,
            gemini_model=os.getenv("GEMINI_MODEL"),
            openai_api_key=openai_api_key,
            openai_model=os.getenv("OPENAI_MODEL"),
            preferred_provider=os.getenv("AI_PROVIDER", "auto"),
        )

        self.wave_phase = 0.0
        self.wave_job = None
        self.wave_mode = "idle"
        self.speech_stop_job = None

        self.read_aloud = tk.BooleanVar(value=False)
        self.pages = {}
        self.nav_buttons = {}
        self._build_dashboard()
        self._show_visualizer()

        self._append_chat("ALICE", "Hallo! Wie kann ich dir helfen?")
        self.waiting_for_response = False
        self._draw_wave()

    def _build_dashboard(self):
        self.dashboard = tk.Frame(self, bg=COLORS["app_bg"])
        self.dashboard.pack(fill=tk.BOTH, expand=True)

        sidebar = tk.Frame(self.dashboard, bg=COLORS["sidebar"], width=180)
        sidebar.pack(side=tk.LEFT, fill=tk.Y)
        sidebar.pack_propagate(False)

        tk.Label(
            sidebar,
            text="ALICE",
            bg=COLORS["sidebar"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 22, "bold"),
        ).pack(anchor="w", padx=18, pady=(22, 4))

        tk.Label(
            sidebar,
            text="Dashboard",
            bg=COLORS["sidebar"],
            fg=COLORS["primary_soft"],
            font=(FONT_FAMILY, 11),
        ).pack(anchor="w", padx=18, pady=(0, 22))

        self._add_nav_button(sidebar, "visualizer", "Visualizer", self._show_visualizer)
        self._add_nav_button(sidebar, "chat", "Chat", self._show_chat)
        self._add_nav_button(sidebar, "memories", "Memories", self._show_memories)

        tk.Frame(sidebar, bg=COLORS["sidebar"]).pack(fill=tk.BOTH, expand=True)
        tk.Button(sidebar, text="Profil", command=self.open_profile).pack(
            fill=tk.X,
            padx=14,
            pady=(0, 18),
        )

        self.content = tk.Frame(self.dashboard, bg=COLORS["app_bg"])
        self.content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._build_visualizer_page()
        self._build_chat_page()
        self._build_memories_page()

    def _add_nav_button(self, parent, key, text, command):
        button = tk.Button(
            parent,
            text=text,
            command=command,
            anchor="w",
            bg=COLORS["button"],
            fg=COLORS["muted"],
            activebackground=COLORS["button_active"],
            activeforeground=COLORS["text"],
            relief=tk.FLAT,
            font=(FONT_FAMILY, 13),
            padx=14,
            pady=10,
        )
        button.pack(fill=tk.X, padx=12, pady=4)
        self.nav_buttons[key] = button

    def _build_visualizer_page(self):
        page = tk.Frame(self.content, bg=COLORS["app_bg"])
        self.pages["visualizer"] = page

        header = tk.Frame(page, bg=COLORS["app_bg"])
        header.pack(fill=tk.X, padx=24, pady=(22, 0))
        tk.Label(
            header,
            text="Visualizer",
            bg=COLORS["app_bg"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 24, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Direkte Eingabe bleibt hier immer erreichbar.",
            bg=COLORS["app_bg"],
            fg=COLORS["muted"],
            font=(FONT_FAMILY, 12),
        ).pack(anchor="w", pady=(4, 0))

        self.visual_frame = tk.Frame(page, bg=COLORS["app_bg"])
        self.visual_frame.pack(fill=tk.BOTH, expand=True, padx=24, pady=(10, 0))

        self.wave_canvas = tk.Canvas(
            self.visual_frame,
            bg=COLORS["app_bg"],
            highlightthickness=0,
        )
        self.wave_canvas.pack(fill=tk.BOTH, expand=True)
        self.wave_canvas.bind("<Configure>", lambda event: self._draw_wave())

        self.status_label = tk.Label(
            self.visual_frame,
            text="ALICE bereit",
            bg=COLORS["app_bg"],
            fg=COLORS["primary_soft"],
            font=(FONT_FAMILY, 16),
        )
        self.status_label.pack(fill=tk.X, pady=(0, 18))

        self.input_frame = tk.Frame(page, bg=COLORS["app_bg"])
        self.input_frame.pack(fill=tk.X, padx=24, pady=(0, 22))
        self._build_input_controls(self.input_frame)

    def _build_chat_page(self):
        page = tk.Frame(self.content, bg=COLORS["app_bg"])
        self.pages["chat"] = page

        chat_header = tk.Frame(page, bg=COLORS["app_bg"])
        chat_header.pack(fill=tk.X, padx=18, pady=(18, 0))
        tk.Label(
            chat_header,
            text="Chat",
            bg=COLORS["app_bg"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 24, "bold"),
        ).pack(anchor="w")

        self.chat_area = scrolledtext.ScrolledText(
            page,
            wrap=tk.WORD,
            state=tk.DISABLED,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief=tk.FLAT,
        )
        self.chat_area.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)

    def _build_memories_page(self):
        page = tk.Frame(self.content, bg=COLORS["app_bg"])
        self.pages["memories"] = page

        header = tk.Frame(page, bg=COLORS["app_bg"])
        header.pack(fill=tk.X, padx=24, pady=(22, 0))
        tk.Label(
            header,
            text="Memories",
            bg=COLORS["app_bg"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 24, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Profilinfos, Erinnerungen, Termine und To-dos.",
            bg=COLORS["app_bg"],
            fg=COLORS["muted"],
            font=(FONT_FAMILY, 12),
        ).pack(anchor="w", pady=(4, 0))

        grid = tk.Frame(page, bg=COLORS["app_bg"])
        grid.pack(fill=tk.BOTH, expand=True, padx=24, pady=18)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        grid.rowconfigure(0, weight=1)
        grid.rowconfigure(1, weight=1)

        self.profile_memory = self._build_memory_card(grid, "Profil", 0, 0)
        self.reminders_memory = self._build_memory_card(grid, "Erinnerungen", 0, 1)
        self.appointments_memory = self._build_memory_card(grid, "Termine", 1, 0)
        self.todos_memory = self._build_memory_card(grid, "To-dos", 1, 1)

        add_frame = tk.Frame(page, bg=COLORS["app_bg"])
        add_frame.pack(fill=tk.X, padx=24, pady=(0, 22))

        self.memory_entry = tk.Entry(
            add_frame,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            insertbackground=COLORS["primary_soft"],
            relief=tk.FLAT,
            font=(FONT_FAMILY, 13),
        )
        self.memory_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=8)
        self.memory_entry.insert(0, "Neue Erinnerung")
        self.memory_entry.bind("<FocusIn>", self._clear_memory_placeholder)

        tk.Button(add_frame, text="Erinnerung", command=self._add_dashboard_reminder).pack(
            side=tk.LEFT,
            padx=(10, 0),
            ipady=3,
        )
        tk.Button(add_frame, text="Profil bearbeiten", command=self.open_profile).pack(
            side=tk.LEFT,
            padx=(8, 0),
            ipady=3,
        )

    def _build_memory_card(self, parent, title, row, column):
        card = tk.Frame(parent, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        card.grid(row=row, column=column, sticky="nsew", padx=8, pady=8)
        tk.Label(
            card,
            text=title,
            bg=COLORS["surface"],
            fg=COLORS["primary_soft"],
            font=(FONT_FAMILY, 14, "bold"),
        ).pack(anchor="w", padx=14, pady=(12, 6))
        text = tk.Text(
            card,
            height=7,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            relief=tk.FLAT,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        text.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))
        return text

    def _build_input_controls(self, parent):
        controls = tk.Frame(parent, bg=COLORS["app_bg"])
        controls.pack(fill=tk.X)

        self.read_aloud_check = tk.Checkbutton(
            controls,
            text="Vorlesen",
            variable=self.read_aloud,
            bg=COLORS["app_bg"],
            fg=COLORS["muted"],
            selectcolor=COLORS["surface"],
            activebackground=COLORS["app_bg"],
            activeforeground=COLORS["text"],
            font=(FONT_FAMILY, 12),
        )
        self.read_aloud_check.pack(side=tk.LEFT)

        self.entry = tk.Entry(
            controls,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            insertbackground=COLORS["primary_soft"],
            relief=tk.FLAT,
            font=(FONT_FAMILY, 15),
        )
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=10, padx=(10, 0))
        self.entry.bind("<Return>", self.on_send)

        self.send_button = tk.Button(controls, text="Senden", command=self.on_send)
        self.send_button.pack(side=tk.LEFT, padx=(10, 0), ipady=5)

        self.start_listen_button = tk.Button(
            controls,
            text="Aufnahme",
            command=self.start_listening,
        )
        self.start_listen_button.pack(side=tk.LEFT, padx=(8, 0), ipady=5)

        self.stop_listen_button = tk.Button(
            controls,
            text="Stop",
            command=self.stop_listening,
            state=tk.DISABLED,
        )
        self.stop_listen_button.pack(side=tk.LEFT, padx=(8, 0), ipady=5)

        self.recording_indicator = tk.Canvas(
            controls,
            width=14,
            height=14,
            bg=COLORS["app_bg"],
            highlightthickness=0,
        )
        self.recording_dot = self.recording_indicator.create_oval(
            2,
            2,
            12,
            12,
            fill=COLORS["muted"],
            outline="",
        )
        self.recording_indicator.pack(side=tk.LEFT, padx=(10, 0))

        self.recording_status = tk.Label(
            controls,
            text="Bereit",
            bg=COLORS["app_bg"],
            fg=COLORS["muted"],
        )
        self.recording_status.pack(side=tk.LEFT, padx=(4, 0))

    def _show_page(self, key):
        for page in self.pages.values():
            page.pack_forget()
        self.pages[key].pack(fill=tk.BOTH, expand=True)
        self.current_page = key
        for nav_key, button in self.nav_buttons.items():
            if nav_key == key:
                button.configure(bg=COLORS["button_active"], fg=COLORS["text"])
            else:
                button.configure(bg=COLORS["button"], fg=COLORS["muted"])

    def _show_visualizer(self):
        self._show_page("visualizer")
        self.entry.focus_set()
        self._draw_wave()

    def _show_chat(self):
        self._show_page("chat")

    def _show_memories(self):
        self._refresh_memories()
        self._show_page("memories")

    def _clear_memory_placeholder(self, event=None):
        if self.memory_entry.get() == "Neue Erinnerung":
            self.memory_entry.delete(0, tk.END)

    def _add_dashboard_reminder(self):
        text = self.memory_entry.get().strip()
        if not text or text == "Neue Erinnerung":
            return
        self.brain.add_user_reminder(text)
        self.memory_entry.delete(0, tk.END)
        self._refresh_memories()

    def _set_text_content(self, widget, lines):
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert(tk.END, "\n".join(lines) if lines else "Keine Einträge.")
        widget.configure(state=tk.DISABLED)

    def _refresh_memories(self):
        prefs = {
            key: value
            for key, value in self.brain.memory.get("prefs", {}).items()
            if key not in ("appointments", "todos", "reminders")
        }
        profile_lines = [f"{key}: {value}" for key, value in prefs.items()]
        self._set_text_content(self.profile_memory, profile_lines)

        self._set_text_content(self.reminders_memory, self.brain.get_user_reminders())

        appointment_lines = []
        for appointment in self.brain.get_user_appointments():
            title = appointment.get("title", "")
            date = appointment.get("date", "")
            note = appointment.get("note", "")
            line = f"{date} - {title}".strip(" -")
            if note:
                line += f" ({note})"
            appointment_lines.append(line)
        self._set_text_content(self.appointments_memory, appointment_lines)

        todo_lines = []
        for todo in self.brain.get_user_todos():
            title = todo.get("title", "")
            date = todo.get("date", "")
            note = todo.get("note", "")
            done = "erledigt" if todo.get("done") else "offen"
            line = f"{title} - {done}"
            if date:
                line += f" am {date}"
            if note:
                line += f" ({note})"
            todo_lines.append(line)
        self._set_text_content(self.todos_memory, todo_lines)

    def _append_chat(self, speaker, text):
        self.chat_area.configure(state=tk.NORMAL)
        self.chat_area.insert(tk.END, f"{speaker}: {text}\n\n")
        self.chat_area.configure(state=tk.DISABLED)
        self.chat_area.see(tk.END)

    def _draw_wave(self):
        canvas = self.wave_canvas
        width = max(canvas.winfo_width(), 1)
        height = max(canvas.winfo_height(), 1)
        center_y = height / 2
        canvas.delete("wave")

        if self.wave_mode == "idle":
            amplitude = 14
            speed_glow = "#1f3b4d"
            line_color = COLORS["primary"]
            core_color = COLORS["surface_alt"]
            bar_color = "#2f6f73"
        elif self.wave_mode == "thinking":
            amplitude = 30
            speed_glow = "#0e7490"
            line_color = COLORS["primary_soft"]
            core_color = COLORS["primary"]
            bar_color = "#2dd4bf"
        else:
            amplitude = 48
            speed_glow = "#14b8a6"
            line_color = "#99f6e4"
            core_color = COLORS["primary_soft"]
            bar_color = "#ccfbf1"

        center_x = width / 2
        max_radius = min(width, height) * 0.28
        for offset, color, line_width in (
            (0, COLORS["surface"], 2),
            (34, "#164e63", 2),
            (68, "#0f766e", 1),
        ):
            radius = max_radius + offset + math.sin(self.wave_phase * 0.7 + offset) * 5
            canvas.create_oval(
                center_x - radius,
                center_y - radius,
                center_x + radius,
                center_y + radius,
                outline=color,
                width=line_width,
                tags="wave",
            )

        core_radius = min(52, max(34, min(width, height) * 0.08))
        canvas.create_oval(
            center_x - core_radius,
            center_y - core_radius,
            center_x + core_radius,
            center_y + core_radius,
            outline=core_color,
            width=3,
            tags="wave",
        )
        bar_count = 38
        bar_gap = width / (bar_count + 1)
        for index in range(bar_count):
            x = bar_gap * (index + 1)
            distance = abs((x - center_x) / max(center_x, 1))
            envelope = max(0.12, 1 - distance**1.7)
            motion = math.sin(self.wave_phase * 1.7 + index * 0.58)
            detail = math.sin(self.wave_phase * 2.6 - index * 0.21) * 0.35
            bar_height = (amplitude * 1.25) * envelope * (0.65 + abs(motion + detail) * 0.45)
            canvas.create_line(
                x,
                center_y - bar_height,
                x,
                center_y + bar_height,
                fill=bar_color,
                width=2,
                tags="wave",
            )

        for index, factor in enumerate((1.0, 0.72, 0.48, 0.28)):
            points = []
            frequency = 0.018 + index * 0.006
            phase = self.wave_phase * (1.15 + index * 0.22)
            local_amplitude = amplitude * factor
            for x in range(0, width + 6, 6):
                distance = abs((x - center_x) / max(center_x, 1))
                envelope = max(0.2, 1 - distance**1.9)
                y = center_y + math.sin(x * frequency + phase) * local_amplitude * envelope
                y += math.sin(x * frequency * 3.2 - phase * 0.8) * local_amplitude * 0.18
                points.extend((x, y))
            canvas.create_line(
                *points,
                fill=speed_glow if index else line_color,
                width=max(1, 5 - index),
                smooth=True,
                tags="wave",
            )

        if self.wave_mode != "idle":
            pulse = core_radius * 0.55 + math.sin(self.wave_phase * 1.8) * 9
            canvas.create_oval(
                center_x - pulse,
                center_y - pulse,
                center_x + pulse,
                center_y + pulse,
                fill=COLORS["primary_soft"],
                outline="",
                stipple="gray50",
                tags="wave",
            )

    def _start_wave(self, mode, status):
        self.wave_mode = mode
        self.status_label.configure(
            text=status,
            fg=COLORS["primary_soft"] if mode != "idle" else COLORS["muted"],
        )
        if self.wave_job is None:
            self._animate_wave()
        else:
            self._draw_wave()

    def _animate_wave(self):
        self.wave_phase += 0.22 if self.wave_mode == "speaking" else 0.14
        self._draw_wave()
        if self.wave_mode == "idle":
            self.wave_job = None
            return
        self.wave_job = self.after(33, self._animate_wave)

    def _stop_wave(self):
        self.wave_mode = "idle"
        self.status_label.configure(text="ALICE bereit", fg=COLORS["muted"])
        self._draw_wave()

    def _schedule_speech_wave_stop(self, text):
        if self.speech_stop_job is not None:
            self.after_cancel(self.speech_stop_job)
        estimated_ms = min(18000, max(2200, int(len(text) * 85)))
        self.speech_stop_job = self.after(estimated_ms, self._finish_speech_wave)

    def _finish_speech_wave(self):
        self.speech_stop_job = None
        if not self.waiting_for_response:
            self._stop_wave()

    def on_send(self, event=None):
        if self.waiting_for_response:
            return
        user_text = self.entry.get().strip()
        if not user_text:
            return
        self.entry.delete(0, tk.END)
        self._append_chat("Du", user_text)
        self._set_waiting_for_response(True)
        self._start_wave("thinking", "ALICE denkt")
        self._append_chat("ALICE", "Ich denke kurz nach...")

        def worker():
            try:
                reply = self.brain.get_response(user_text)
            except Exception as exc:
                reply = f"Fehler: {exc}"
            self.after(0, self._finish_response, reply)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_response(self, reply):
        self._append_chat("ALICE", reply)
        self._set_waiting_for_response(False)
        if self.read_aloud.get() and not reply.startswith("Fehler:"):
            self._start_wave("speaking", "ALICE spricht")
            threading.Thread(target=self.brain.speak, args=(reply,), daemon=True).start()
            self._schedule_speech_wave_stop(reply)
        else:
            self._stop_wave()

    def _set_waiting_for_response(self, waiting):
        self.waiting_for_response = waiting
        state = tk.DISABLED if waiting else tk.NORMAL
        self.send_button.configure(state=state)
        self.entry.configure(state=tk.NORMAL)
        self.entry.focus_set()

    def start_listening(self):
        self.start_listen_button.configure(state=tk.DISABLED)
        self.stop_listen_button.configure(state=tk.NORMAL)
        self._set_recording_state(True, "Aufnahme läuft")
        try:
            self.brain.start_listening(
                on_text=lambda text: self.after(0, self.show_spoken_text, text),
                on_error=lambda error: self.after(0, self.show_listening_error, error),
            )
        except Exception as exc:
            self.stop_listening()
            self._append_chat("ALICE", f"Fehler: {exc}")

    def stop_listening(self):
        self.brain.stop_listening()
        self.start_listen_button.configure(state=tk.NORMAL)
        self.stop_listen_button.configure(state=tk.DISABLED)
        self._set_recording_state(False, "Bereit")

    def show_spoken_text(self, spoken_text):
        current_text = self.entry.get().strip()
        if current_text:
            spoken_text = f"{current_text} {spoken_text}"
        self.entry.delete(0, tk.END)
        self.entry.insert(0, spoken_text)
        self.entry.focus_set()
        self.recording_status.configure(text="Text erkannt")

    def show_listening_error(self, error):
        self.recording_status.configure(text=error)

    def _set_recording_state(self, is_recording, status):
        color = "#ef4444" if is_recording else COLORS["muted"]
        self.recording_indicator.itemconfigure(self.recording_dot, fill=color)
        self.recording_status.configure(text=status)

    def open_profile(self):
        dialog = tk.Toplevel(self)
        dialog.title("Profil")
        dialog.geometry("620x620")
        dialog.grab_set()

        profile_frame = tk.LabelFrame(dialog, text="Stammdaten")
        profile_frame.pack(fill=tk.X, padx=12, pady=(12, 8))

        tk.Label(profile_frame, text="Name").pack(anchor="w", padx=8, pady=(8, 0))
        name_entry = tk.Entry(profile_frame)
        name_entry.pack(fill=tk.X, padx=8)
        name_entry.insert(0, self.brain.get_user_info("name"))

        tk.Label(profile_frame, text="Studium").pack(anchor="w", padx=8, pady=(8, 0))
        study_entry = tk.Entry(profile_frame)
        study_entry.pack(fill=tk.X, padx=8, pady=(0, 8))
        study_entry.insert(0, self.brain.get_user_info("studium"))

        reminders_frame = tk.LabelFrame(dialog, text="Permanente Erinnerungen")
        reminders_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=8)

        reminders_box = tk.Listbox(reminders_frame, height=4)
        reminders_box.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 6))

        for reminder in self.brain.get_user_reminders():
            reminders_box.insert(tk.END, reminder)

        tk.Label(reminders_frame, text="Neue Erinnerung").pack(anchor="w", padx=8)
        reminder_entry = tk.Entry(reminders_frame)
        reminder_entry.pack(fill=tk.X, padx=8, pady=(0, 8))

        appointments_frame = tk.LabelFrame(dialog, text="Termine")
        appointments_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=8)

        appointments_box = tk.Listbox(appointments_frame, height=6)
        appointments_box.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 6))

        for appointment in self.brain.get_user_appointments():
            title = appointment.get("title", "")
            date = appointment.get("date", "")
            note = appointment.get("note", "")
            text = f"{date} - {title}"
            if note:
                text += f" ({note})"
            appointments_box.insert(tk.END, text)

        tk.Label(appointments_frame, text="Neuer Termin (Titel | Datum | Notiz)").pack(
            anchor="w", padx=8
        )
        appt_entry = tk.Entry(appointments_frame)
        appt_entry.pack(fill=tk.X, padx=8, pady=(0, 8))

        todos_frame = tk.LabelFrame(dialog, text="To-dos")
        todos_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=8)

        todos_box = tk.Listbox(todos_frame, height=6)
        todos_box.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 6))

        for todo in self.brain.get_user_todos():
            title = todo.get("title", "")
            date = todo.get("date", "")
            note = todo.get("note", "")
            done = "erledigt" if todo.get("done") else "offen"
            text = f"{title} - {done}"
            if date:
                text += f" am {date}"
            if note:
                text += f" ({note})"
            todos_box.insert(tk.END, text)

        tk.Label(todos_frame, text="Neues To-do (Aufgabe | Datum | Notiz)").pack(
            anchor="w", padx=8
        )
        todo_entry = tk.Entry(todos_frame)
        todo_entry.pack(fill=tk.X, padx=8, pady=(0, 8))

        def save_profile():
            name = name_entry.get().strip()
            study = study_entry.get().strip()
            reminder = reminder_entry.get().strip()
            appt = appt_entry.get().strip()
            todo = todo_entry.get().strip()
            ics_path = ""

            if name:
                self.brain.set_user_info("name", name)
            if study:
                self.brain.set_user_info("studium", study)
            if reminder:
                self.brain.add_user_reminder(reminder)
            if appt:
                parts = [p.strip() for p in appt.split("|")]
                title = parts[0] if len(parts) > 0 else ""
                date = parts[1] if len(parts) > 1 else ""
                note = parts[2] if len(parts) > 2 else ""
                if title and date:
                    ics_path = self.brain.add_user_appointment(title, date, note)
            if todo:
                parts = [p.strip() for p in todo.split("|")]
                title = parts[0] if len(parts) > 0 else ""
                date = parts[1] if len(parts) > 1 else ""
                note = parts[2] if len(parts) > 2 else ""
                if title:
                    self.brain.add_user_todo(title, date, note)

            dialog.destroy()
            if hasattr(self, "profile_memory"):
                self._refresh_memories()
            if ics_path:
                messagebox.showinfo("ICS aktualisiert", f"ICS-Datei aktualisiert:\n{ics_path}")

        save_button = tk.Button(dialog, text="Speichern", command=save_profile)
        save_button.pack(pady=16)


if __name__ == "__main__":
    AliceApp().mainloop()
