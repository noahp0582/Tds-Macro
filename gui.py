"""TDS Macro GUI.

Side menu: Home, Strats, Setup, Settings, plus Developer, Moderation, Stats and All settings
when "Show advanced pages" is on.
The macro runs in a worker thread. Log lines and recorder questions reach tkinter
through a queue polled with after(), so tkinter is only touched from its own thread.
"""

import json
import os
import queue
import webbrowser
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from pathlib import Path

import launcher
from tds import community, config, devlog, moderation, parttest, recovery, runner, scanner, strat as S, tuner, vision
from tds.context import Context
from tds.recorder import Recorder

MODES = ["Easy", "Casual", "Intermediate", "Molten", "Fallen", "Hardcore", "Voidcore"]
TEMPLATES = [(name, what) for name, what, _ in config.DETECTABLES]


def scan_ok(path, trusted=False):
    """Scan a strat before use. Danger blocks it; warnings ask. Returns True when it may be used."""
    report, _ = scanner.scan_file(path, trusted)
    if report.level == scanner.DANGER:
        messagebox.showerror("Blocked by the safety scan", report.text())
        return False
    if report.level == scanner.WARNING:
        return messagebox.askyesno("Safety scan warnings", report.text() + "\n\nUse it anyway?")
    return True


def open_path(path):
    """Open a folder in the file manager (Windows), or show where it is."""
    try:
        os.startfile(path)
    except AttributeError:
        messagebox.showinfo("Folder", str(path))


def terms_dialog(app, text):
    """Show the community terms. True when the user presses I agree."""
    colors = PALETTE[app.cfg["ui"].get("theme", "dark")]
    window = tk.Toplevel(app, bg=colors["bg"])
    window.title("Community terms")
    window.transient(app)
    box = ScrolledText(window, width=90, height=28, wrap="word", padx=10, pady=8)
    box.insert("1.0", text)
    box.configure(state="disabled")
    box.pack(fill="both", expand=True, padx=12, pady=(12, 6))
    agreed = tk.BooleanVar(value=False)
    buttons = tk.Frame(window, bg=colors["bg"])  # a plain Tk frame: the Toplevel has no ttk background
    buttons.pack(fill="x", padx=12, pady=(0, 12))
    ttk.Button(buttons, text="I agree", style="Accent.TButton",
               command=lambda: (agreed.set(True), window.destroy())).pack(side="right")
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="right", padx=6)
    restyle(window, colors)
    window.grab_set()
    window.wait_window()
    return agreed.get()


def ensure_terms(app, ask=terms_dialog):
    """Ask for the community terms once per version before anything is posted. True when agreed."""
    if app.cfg["community"].get("terms_version") == community.TERMS_VERSION:
        return True
    if not ask(app, community.TERMS):
        return False
    app.cfg["community"]["terms_version"] = community.TERMS_VERSION
    config.save(app.cfg)
    return True


# ---------------------------------------------------------------- screen picking

def drag_box(root, done):
    """Hide the app, freeze the screen like the Snipping Tool and let the user drag a box on that frozen
    picture. Calls done(box, shot): box = (x, y, w, h) in screen pixels, shot = the full screenshot.
    The app always comes back, even if something fails."""
    import pyautogui
    from PIL import ImageEnhance, ImageTk

    root.withdraw()

    def restore():
        root.deiconify()
        root.lift()

    def start():
        try:
            shot = pyautogui.screenshot()
        except Exception as err:
            restore()
            messagebox.showerror("Screenshot", f"Could not take a screenshot: {err}")
            return
        overlay = tk.Toplevel(root)
        overlay.overrideredirect(True)  # a plain borderless window: no see-through layer, which can freeze
        overlay.geometry(f"{shot.width}x{shot.height}+0+0")
        overlay.attributes("-topmost", True)
        canvas = tk.Canvas(overlay, cursor="cross", highlightthickness=0, width=shot.width, height=shot.height)
        canvas.pack(fill="both", expand=True)
        picture = ImageTk.PhotoImage(ImageEnhance.Brightness(shot).enhance(0.6), master=overlay)
        canvas.create_image(0, 0, image=picture, anchor="nw")
        canvas.picture = picture  # Tk drops images nobody holds
        canvas.create_text(shot.width // 2, 30, text="Drag a box around it.  Esc or right-click cancels.",
                           fill="white", font=(FONT, 14, "bold"))
        state = {}

        def close(box=None):
            if state.get("closed"):
                return
            state["closed"] = True
            overlay.destroy()
            restore()
            if box and box[2] > 3 and box[3] > 3:
                try:
                    done(box, shot)
                except Exception as err:
                    messagebox.showerror("Screenshot", str(err))

        def press(event):
            state["start"] = (event.x, event.y)
            state["rect"] = canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="red", width=2)

        def drag(event):
            if "rect" in state:
                canvas.coords(state["rect"], *state["start"], event.x, event.y)

        def release(event):
            x0, y0 = state.get("start", (event.x, event.y))
            close((min(x0, event.x), min(y0, event.y), abs(event.x - x0), abs(event.y - y0)))

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        canvas.bind("<ButtonPress-3>", lambda _: close())
        overlay.bind("<Escape>", lambda _: close())
        overlay.after(120000, close)  # never leave the app hidden
        overlay.focus_force()

    root.after(300, start)  # let the app window disappear before the screenshot


def capture_template(root, name, done):
    def save(box, shot):
        x, y, w, h = box
        path = config.TEMPLATES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shot.crop((x, y, x + w, y + h)).save(path)  # cut from the frozen picture: no second screenshot
        vision.clear_template_cache()
        done(path)

    drag_box(root, save)


def box_to_fraction(box):
    from tds import window

    left, top, width, height = window.client_rect()
    x, y, w, h = box
    return [round((x - left) / width, 4), round((y - top) / height, 4), round(w / width, 4), round(h / height, 4)]


# ---------------------------------------------------------------- Strategies tab

# ---------------------------------------------------------------- look

FONT = "Segoe UI"
PALETTE = {
    "dark": {"bg": "#1c1c1c", "field": "#2b2b2b", "fg": "#f2f2f2", "muted": "#9aa0a6", "select": "#2f6fb3",
             "menu": "#202020", "menu_on": "#2d2d2d", "accent": "#57c8ff"},
    "light": {"bg": "#fafafa", "field": "#ffffff", "fg": "#1c1c1c", "muted": "#5f6368", "select": "#9cc3f5",
              "menu": "#f3f3f3", "menu_on": "#e5e5e5", "accent": "#005fb8"},
}
GREEN, YELLOW, GRAY, RED = "#3fb950", "#d29922", "#8b949e", "#f85149"
# Everything else is found by its words on screen (tds/textread.py); these two have no text.
REQUIRED = ["e_prompt.png", "tower_menu.png"]
# Checked many times a second: a screenshot is much lighter on the CPU than reading the screen.
RECOMMENDED = ["skip.png"]
PHASES = {
    "idle": "Ready", "launch": "Starting Roblox", "lobby": "In the main lobby", "selecting_mode": "Choosing the mode",
    "lobby_load": "Waiting for the lobby to load", "selecting_map": "Voting for the map",
    "match_start": "Waiting for the match to start", "playing_step": "Playing",
    "waiting_for_end": "Waiting for the match to end",
}
ROUTES = {"map_model": "From the lobby spawn to the map selection model (the E prompt should show)",
          "vote_board": "From the map model to the vote board (the E prompt should show)"}
REGIONS = {"money": "Your cash during a match (upgrades wait until you can afford them)",
           "reward_coins": "Coins earned, on the end screen (for coins per hour)",
           "reward_xp": "XP earned, on the end screen (for XP per hour)",
           "map_name": "Map name at the top of the screen during a match",
           "target_text": "Target text in an open tower panel (First, Strongest...)",
           "hardcore_slot_1": "Hardcore board 1 (map name)", "hardcore_slot_2": "Hardcore board 2 (map name)",
           "hardcore_slot_3": "Hardcore board 3 (map name)", "hardcore_slot_4": "Hardcore board 4 (map name)"}


def apply_theme(root, theme):
    """Sun Valley (Windows 11 look) when installed, otherwise the built-in clam theme."""
    try:
        import sv_ttk

        sv_ttk.set_theme(theme)
    except ImportError:
        ttk.Style(root).theme_use("clam")
    colors = PALETTE[theme]
    style = ttk.Style(root)
    style.configure("Title.TLabel", font=(FONT, 20, "bold"))
    style.configure("Heading.TLabel", font=(FONT, 13, "bold"))
    style.configure("Muted.TLabel", foreground=colors["muted"])
    style.configure("Status.TLabel", font=(FONT, 15, "bold"))
    style.configure("Dot.TLabel", font=(FONT, 16))
    style.configure("Big.Accent.TButton", font=(FONT, 13, "bold"), padding=(30, 12))
    style.configure("Stop.TButton", font=(FONT, 13, "bold"), padding=(30, 12), foreground=RED)
    style.configure("Menu.Toolbutton", font=(FONT, 11), padding=(14, 9), anchor="w")
    restyle(root, colors)


def restyle(widget, colors):
    """Plain Tk widgets (lists, text, canvas) do not follow the ttk theme; color them by hand."""
    if isinstance(widget, (tk.Listbox, tk.Text)):
        widget.configure(bg=colors["field"], fg=colors["fg"], selectbackground=colors["select"],
                         highlightthickness=0, borderwidth=0)
        if isinstance(widget, tk.Text):
            widget.configure(insertbackground=colors["fg"])
    elif isinstance(widget, tk.Canvas):
        widget.configure(bg=colors["bg"], highlightthickness=0)
    for child in widget.winfo_children():
        restyle(child, colors)


def text_reading_ok():
    """Windows' built-in reader, or Tesseract (also points it at its default install folder)."""
    from tds import textread

    return textread.backend() == "windows" or launcher.tesseract_ok()


def list_strats():
    """Strat files the Home page offers: strats/ and strats/community/ (never quarantine)."""
    found = sorted(config.STRATS.glob("*.strat")) + sorted((config.STRATS / "community").glob("*.strat"))
    return [p for p in found if p.is_file()]


def setup_status(cfg, strat=None, tesseract=True):
    """What is still missing before a first run. Drives the Home card and the Setup page ticks."""
    required = list(REQUIRED)
    missing = [name for name in required if not (config.TEMPLATES / name).exists()]
    routes = [name for name in ROUTES if not cfg["ui"]["routes_ok"].get(name)]
    return {"tesseract": tesseract, "required": required, "missing": missing, "routes": routes,
            "done": tesseract and not missing and not routes}


def scrollable(parent):
    """A vertically scrolling area. Returns the inner frame to put widgets in."""
    canvas = tk.Canvas(parent, highlightthickness=0)
    bar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
    body = ttk.Frame(canvas)
    body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    window = canvas.create_window((0, 0), window=body, anchor="nw")
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
    canvas.configure(yscrollcommand=bar.set)
    canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))
    canvas.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    return body


def header(parent, title, subtitle=""):
    ttk.Label(parent, text=title, style="Title.TLabel").pack(anchor="w")
    if subtitle:
        ttk.Label(parent, text=subtitle, style="Muted.TLabel").pack(anchor="w", pady=(2, 14))


def card(parent, **pack):
    frame = ttk.Frame(parent, style="Card.TFrame", padding=16)
    frame.pack(fill="x", pady=(0, 12), **pack)
    return frame


def test_walk(app, name, route):
    """Walk one route in Roblox (3 s after OK) and ask whether it reached the E prompt."""
    if not messagebox.askokcancel("Test walk", "Click into Roblox, stand at the start point and wait.\n"
                                  "The walk starts 3 seconds after OK."):
        return
    cfg = json.loads(json.dumps(app.cfg))
    cfg["routes"][name] = route
    ctx = Context(cfg, log=app.log)

    def run():
        try:
            ctx.sleep(3000)
            ctx.focus()
            ctx.walk(name)
        except Exception as err:
            app.log(f"Walk test failed: {err}")
            return
        app.call(lambda: confirm())

    def confirm():
        ok = messagebox.askyesno("Test walk", "Did your character stop where the E prompt shows?")
        app.cfg["routes"][name] = route
        app.cfg["ui"]["routes_ok"][name] = ok
        config.save(app.cfg)
        app.refresh_pages()

    threading.Thread(target=run, daemon=True).start()


def route_text(route):
    return ", ".join(f"{key} {ms}" for key, ms in route)


def parse_route(text):
    """'w 1900, d 1500' -> [['w', 1900], ['d', 1500]]."""
    route = []
    for part in text.split(","):
        bits = part.split()
        if len(bits) != 2 or not bits[1].isdigit() or len(bits[0]) > 10:
            raise ValueError(f"'{part.strip()}' should look like 'w 500' (key, then milliseconds)")
        route.append([bits[0].lower(), int(bits[1])])
    if not route:
        raise ValueError("A walk needs at least one step, like 'w 500'")
    return route


# ---------------------------------------------------------------- Home page

class HomePage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=24)
        self.app = app
        self.ctx = self.runner = self.worker = self.hotkeys = None
        self.crashed = False
        self.strat_paths = []
        self._summaries = {}
        header(self, "TDS Macro", "Pick a strat and press Start.")

        self.setup_card = ttk.Frame(self, style="Card.TFrame", padding=14)
        self.setup_text = ttk.Label(self.setup_card, text="", wraplength=520)
        self.setup_text.pack(side="left", fill="x", expand=True)
        ttk.Button(self.setup_card, text="Go to Setup", style="Accent.TButton",
                   command=lambda: app.show("Setup")).pack(side="right")

        strat_card = self.strat_card = card(self)
        ttk.Label(strat_card, text="Strat", style="Heading.TLabel").pack(anchor="w")
        row = ttk.Frame(strat_card)
        row.pack(fill="x", pady=(8, 4))
        self.strat = tk.StringVar()
        self.picker = ttk.Combobox(row, textvariable=self.strat, state="readonly", font=(FONT, 11))
        self.picker.pack(side="left", fill="x", expand=True)
        self.picker.bind("<<ComboboxSelected>>", lambda _: self.show_info())
        ttk.Button(row, text="Add strat file...", command=self.add_strat).pack(side="left", padx=(8, 0))
        self.info = ttk.Label(strat_card, text="", style="Muted.TLabel")
        self.info.pack(anchor="w")

        run_card = card(self)
        controls = ttk.Frame(run_card)
        controls.pack(fill="x")
        self.start_button = ttk.Button(controls, text="▶  Start", style="Big.Accent.TButton", command=self.toggle)
        self.start_button.pack(side="left")
        self.pause_button = ttk.Button(controls, text="Pause", command=self.pause, state="disabled")
        self.pause_button.pack(side="left", padx=10)
        status = ttk.Frame(run_card)
        status.pack(fill="x", pady=(14, 0))
        self.dot = ttk.Label(status, text="●", style="Dot.TLabel", foreground=GRAY)
        self.dot.pack(side="left")
        self.status = ttk.Label(status, text="Ready", style="Status.TLabel")
        self.status.pack(side="left", padx=(6, 0))
        self.counts = ttk.Label(run_card, text="No matches yet", style="Muted.TLabel")
        self.counts.pack(anchor="w", pady=(4, 0))

        toggles = ttk.Frame(self)
        toggles.pack(fill="x")
        self.more_button = ttk.Button(toggles, text="More options ▾", command=self.toggle_more)
        self.more_button.pack(side="left")
        self.details_button = ttk.Button(toggles, text="Show details ▾", command=self.toggle_details)
        self.details_button.pack(side="left", padx=8)

        self.more = ttk.Frame(self, style="Card.TFrame", padding=16)
        self.rotation = tk.BooleanVar(value=app.cfg["options"]["rotation"])
        rot = ttk.Frame(self.more)
        rot.pack(fill="x")
        ttk.Checkbutton(rot, text="Take turns with a second strat:", variable=self.rotation).pack(side="left")
        self.strat2 = tk.StringVar()
        self.picker2 = ttk.Combobox(rot, textvariable=self.strat2, state="readonly")
        self.picker2.pack(side="left", fill="x", expand=True, padx=(8, 0))
        lim = ttk.Frame(self.more)
        lim.pack(fill="x", pady=(10, 0))
        ttk.Label(lim, text="Stop after").pack(side="left")
        self.matches = tk.IntVar(value=0)
        ttk.Spinbox(lim, from_=0, to=99999, width=6, textvariable=self.matches).pack(side="left", padx=6)
        ttk.Label(lim, text="matches (0 = never stop)", style="Muted.TLabel").pack(side="left")
        self.dry_run = tk.BooleanVar(value=app.cfg["options"]["dry_run"])
        ttk.Checkbutton(self.more, text="Test run (shows what it would do, no clicks)",
                        variable=self.dry_run).pack(anchor="w", pady=(10, 0))

        self.log_box = ScrolledText(self, height=12, state="disabled", font=("Consolas", 9), wrap="word")
        self.refresh()
        self.after(300, self.tick)

    # ------------------------------------------------ strats

    def refresh(self):
        self.strat_paths = list_strats()
        names = [self.title_of(p) for p in self.strat_paths]
        self.picker.configure(values=names)
        self.picker2.configure(values=names)
        if names and self.strat.get() not in names:
            self.strat.set(names[0])
        if not names:
            self.strat.set("")
            self.picker.set("No strats yet: press 'Add strat file...'")
        self.show_info()

    def summary(self, path):
        """(title, map, mode) for a strat file, parsed once per file version."""
        try:
            key = (str(path), path.stat().st_mtime, path.stat().st_size)
        except OSError:
            return path.stem + "  (missing file)", "", ""
        if key not in self._summaries:
            try:
                strat = S.load(path)
                title = strat.title + ("  (community)" if path.parent.name == "community" else "")
                self._summaries[key] = (title, strat.map, strat.difficulty)
            except (OSError, S.StratError):
                self._summaries[key] = (path.stem + "  (broken file)", "", "")
        return self._summaries[key]

    def title_of(self, path):
        return self.summary(path)[0]

    def strat_rows(self):
        """What the phone's !strats shows: the same list and names as the Home dropdown."""
        return [self.summary(p) for p in list_strats()]

    def selected(self, var=None):
        name = (var or self.strat).get()
        names = [self.title_of(p) for p in self.strat_paths]
        return self.strat_paths[names.index(name)] if name in names else None

    def current_strat(self):
        path = self.selected()
        try:
            return S.load(path) if path else None
        except (OSError, S.StratError):
            return None

    def show_info(self):
        strat = self.current_strat()
        if strat:
            towers = ", ".join(strat.required_towers) or "any"
            self.info.configure(text=f"{strat.map or '?'}  ·  {strat.difficulty or '?'}  ·  Towers: {towers}")
        else:
            self.info.configure(text="Strats are .strat files. Get them from the Strats page or a friend.")
        status = setup_status(self.app.cfg, strat, self.app.tesseract)
        if status["done"]:
            self.setup_card.pack_forget()
        else:
            parts = []
            if not status["tesseract"]:
                parts.append("set up text reading")
            if status["missing"]:
                done = len(status["required"]) - len(status["missing"])
                parts.append(f"take screenshots ({done} of {len(status['required'])} done)")
            if status["routes"]:
                parts.append("test the walk to the map board")
            self.setup_text.configure(text="Finish setup first: " + ", ".join(parts) + ".")
            self.setup_card.pack(fill="x", pady=(0, 12), before=self.strat_card)

    def add_strat(self):
        path = filedialog.askopenfilename(title="Add a strat", filetypes=[("Strat", "*.strat"), ("All", "*.*")])
        if not path or not scan_ok(path):
            return
        target = config.STRATS / Path(path).name
        if Path(path).resolve() != target.resolve():
            target.write_bytes(Path(path).read_bytes())
        self.refresh()
        self.strat.set(self.title_of(target))
        self.show_info()

    # ------------------------------------------------ running

    def running(self):
        return self.worker is not None and self.worker.is_alive()

    def toggle(self):
        self.stop() if self.running() else self.start()

    def start(self, interactive=True):
        """Start a run. From the phone (interactive=False) there are no dialogs: returns the reason
        it cannot start, or None when started."""
        def problem(title, text):
            if interactive:
                messagebox.showinfo(title, text)
            return text

        if self.running():
            return problem("Already running", "Already running.")
        paths = [self.selected()]
        if self.rotation.get() and self.selected(self.strat2):
            paths.append(self.selected(self.strat2))
        if not paths[0]:
            return problem("Pick a strat", "Pick a strat first, or add one with 'Add strat file...'.")
        try:
            strats = [S.load(p) for p in paths]
            recovery.launch_link(self.app.cfg["roblox"]["vip_link"])
        except (OSError, S.StratError, ValueError) as err:
            return problem("Cannot start", str(err))
        if interactive:
            if not all(scan_ok(p) for p in paths):
                return "Not started"
        else:
            for path in paths:
                # local files; skip the slow Defender pass so the phone reply never times out
                report, _ = scanner.scan_file(path, antivirus_scan=False)
                if report.level == scanner.DANGER:
                    return "Blocked by the safety scan:\n" + report.text()
        dry = self.dry_run.get()
        self.ctx = Context(self.app.cfg, log=self.app.log, dry_run=dry, dev=devlog.DevLog(self.app.cfg, capture=not dry))
        self.runner = runner.Runner(self.ctx, strats, len(strats) > 1, self.matches.get())
        self.runner.listeners.append(self.app.runner_event)
        try:
            self.hotkeys = runner.start_hotkeys(self.ctx)
        except Exception as err:
            self.app.log(f"Hotkeys unavailable: {err}")
        self.crashed = False
        self.worker = threading.Thread(target=self.run_worker, daemon=True)
        self.worker.start()
        self.start_button.configure(text="■  Stop", style="Stop.TButton")
        self.pause_button.configure(state="normal")
        return None

    def remote_switch(self, index):
        """Phone !switch: select a strat now, or after the current match when running."""
        paths = list_strats()
        if not 0 <= index < len(paths):
            return "That strat is gone. Send !strats for the current list."
        report, _ = scanner.scan_file(paths[index], antivirus_scan=False)  # see start(): keep the reply fast
        if report.level == scanner.DANGER:
            return "Blocked by the safety scan:\n" + report.text()
        try:
            strat = S.load(paths[index])
        except (OSError, S.StratError) as err:
            return f"Cannot read that strat: {err}"
        self.refresh()
        self.strat.set(self.title_of(paths[index]))
        self.show_info()
        if self.running():
            self.runner.switch_strat(strat)
            return f"Switching to {strat.title} after this match."
        return f"Selected {strat.title}. Send !start to begin."

    def set_paused(self, paused):
        if not self.running():
            return "Not running."
        if paused != self.ctx.pause_event.is_set():
            self.pause()
        return "Paused." if paused else "Resumed."

    def run_worker(self):
        try:
            self.runner.run()
        except Exception as err:
            self.crashed = True
            self.app.log(f"Crashed: {err!r}")
        finally:
            if self.hotkeys:
                self.hotkeys.stop()

    def pause(self):
        if not self.ctx:
            return
        if self.ctx.pause_event.is_set():
            self.ctx.pause_event.clear()
            self.pause_button.configure(text="Pause")
            self.app.log("Resumed")
        else:
            self.ctx.pause_event.set()
            self.pause_button.configure(text="Resume")
            self.app.log("Paused")

    def stop(self):
        if self.ctx:
            self.ctx.stop_event.set()
            self.status.configure(text="Stopping...")

    def tick(self):
        if self.runner:
            r, ctx = self.runner, self.ctx
            if self.running():
                text = PHASES.get(ctx.phase_name, ctx.phase_name.replace("_", " ").capitalize())
                line = ctx.dev.line
                if ctx.phase_name == "playing_step" and line:
                    steps = [s.line for s in r.strat.steps]
                    if line in steps:
                        text += f"  ·  step {steps.index(line) + 1} of {len(steps)}"
                paused = ctx.pause_event.is_set()
                self.dot.configure(foreground=YELLOW if paused else GREEN)
                self.status.configure(text="Paused" if paused else text)
            elif self.start_button.cget("text") != "▶  Start":
                self.start_button.configure(text="▶  Start", style="Big.Accent.TButton")
                self.pause_button.configure(text="Pause", state="disabled")
                self.dot.configure(foreground=RED if self.crashed else GRAY)
                self.status.configure(text="Stopped with an error (see details)" if self.crashed else "Ready")
            text = f"Matches {r.matches}  ·  Wins {r.wins}  ·  Losses {r.losses}"
            if r.rewards_on() and r.matches:
                coins, xp = r.rates()
                text += f"  ·  {coins:,.0f} coins/h  ·  {xp:,.0f} XP/h"
            self.counts.configure(text=text)
        self.after(300, self.tick)

    # ------------------------------------------------ toggles and log

    def toggle_more(self):
        if self.more.winfo_ismapped():
            self.more.pack_forget()
            self.more_button.configure(text="More options ▾")
        else:
            self.more.pack(fill="x", pady=(10, 0), after=self.more_button.master)
            self.more_button.configure(text="More options ▴")

    def toggle_details(self):
        if self.log_box.winfo_ismapped():
            self.log_box.pack_forget()
            self.details_button.configure(text="Show details ▾")
        else:
            self.log_box.pack(fill="both", expand=True, pady=(10, 0))
            self.details_button.configure(text="Hide details ▴")

    def append(self, line):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


# ---------------------------------------------------------------- Discord bridge

class GuiBridge:
    """What the Discord bot may do. Every GUI touch runs on the tkinter thread via call_wait."""

    def __init__(self, app):
        self.app = app

    def status(self):
        home = self.app.home
        return self.app.call_wait(lambda: {"text": home.status.cget("text"), "counts": home.counts.cget("text"),
                                           "running": home.running()}) or {"text": "The app is busy", "counts": "",
                                                                           "running": False}

    def screenshot(self):
        import io

        from tds import window

        rect = window.client_rect()
        if not rect:
            return None
        buffer = io.BytesIO()
        vision.grab(rect).save(buffer, format="PNG")
        return buffer.getvalue()

    def start(self):
        return self.app.call_wait(lambda: self.app.home.start(interactive=False) or "Started.") or "The app is busy."

    def pause(self):
        return self.app.call_wait(lambda: self.app.home.set_paused(True)) or "The app is busy."

    def resume(self):
        return self.app.call_wait(lambda: self.app.home.set_paused(False)) or "The app is busy."

    def stop(self):
        def stop():
            if not self.app.home.running():
                return "Not running."
            self.app.home.stop()
            return "Stopping."
        return self.app.call_wait(stop) or "The app is busy."

    def list_strats(self):
        return self.app.home.strat_rows()

    def switch(self, index):
        return self.app.call_wait(lambda: self.app.home.remote_switch(index)) or "The app is busy."


# ---------------------------------------------------------------- Setup page

class SetupPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.show_optional = False
        self.part_results = {}  # part key -> (ok, message), kept across refreshes
        self.testing = False
        self.body = scrollable(self)
        self.refresh()

    def step(self, number, title, done, text):
        box = card(self.inner)
        top = ttk.Frame(box)
        top.pack(fill="x")
        ttk.Label(top, text=f"{number}   {title}", style="Heading.TLabel").pack(side="left")
        ttk.Label(top, text="✓ Done" if done else "To do", foreground=GREEN if done else YELLOW).pack(side="right")
        ttk.Label(box, text=text, style="Muted.TLabel", wraplength=600, justify="left").pack(anchor="w", pady=(4, 10))
        return box

    def refresh(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.inner = ttk.Frame(self.body, padding=24)
        self.inner.pack(fill="both", expand=True)
        header(self.inner, "Setup", "Do these once. Each step ticks off when it is done.")
        app = self.app
        strat = app.home.current_strat()
        status = setup_status(app.cfg, strat, app.tesseract)

        box = self.step(1, "Text reading", status["tesseract"],
                        "The macro finds buttons and reads waves and map names by their text. Windows 10 and 11 "
                        "do this by themselves. If this says To do, install Tesseract OCR and press Check again.")
        row = ttk.Frame(box)
        row.pack(anchor="w")
        ttk.Button(row, text="Download", command=lambda: webbrowser.open(launcher.TESSERACT_DOWNLOAD)).pack(side="left")
        ttk.Button(row, text="Check again", command=self.recheck).pack(side="left", padx=8)

        box = self.step(2, "Take 2 screenshots", not status["missing"],
                        "Buttons with words are found by their text, so only these two need a picture. Open Roblox "
                        "where it shows, press Capture, then drag a box around it.")
        names = dict(TEMPLATES)
        for name in status["required"]:
            self.capture_row(box, name, names.get(name, name))
        for name in RECOMMENDED:
            self.capture_row(box, name, names.get(name, name) + "  (recommended: lighter on the CPU)")
        toggle = ttk.Button(box, text=("Hide" if self.show_optional else "Show") + " optional screenshots "
                                      "(only if a button is not found by its text)",
                            command=self.toggle_optional)
        toggle.pack(anchor="w", pady=(10, 0))
        if self.show_optional:
            for name, what in TEMPLATES:
                if name not in REQUIRED and name not in RECOMMENDED:
                    self.capture_row(box, name, what)

        box = self.step(3, "Teach the walk to the map board", not status["routes"],
                        "Times are in milliseconds per key, like 'w 1900, d 1500'. Press Test walk in the lobby "
                        "and adjust until your character stops at the E prompt.")
        for name, what in ROUTES.items():
            self.route_row(box, name, what)

        box = self.step(4, "Screen areas (optional)", all(app.cfg["ui"]["regions_set"].get(r) for r in REGIONS),
                        "Show the macro where to read text. Press Pick, then drag a box over the area in Roblox.")
        for name, what in REGIONS.items():
            row = ttk.Frame(box)
            row.pack(fill="x", pady=2)
            done = app.cfg["ui"]["regions_set"].get(name)
            ttk.Label(row, text="✓" if done else "○", foreground=GREEN if done else GRAY, width=2).pack(side="left")
            ttk.Label(row, text=what).pack(side="left")
            ttk.Button(row, text="Pick", command=lambda n=name: self.pick_region(n)).pack(side="right")

        box = self.step(5, "Test each part", self.part_results and all(ok for ok, _ in self.part_results.values()),
                        "Check one piece at a time. Stand where it says, press Test, then click into Roblox: "
                        "it starts 3 seconds later. F8 stops it. Parts that need a map or mode use the strat "
                        "picked on Home. With Developer mode on, each test is logged with pictures.")
        for key, what, where, _, _ in parttest.PARTS:
            row = ttk.Frame(box)
            row.pack(fill="x", pady=2)
            ok, message = self.part_results.get(key, (None, ""))
            mark, color = {True: ("✓", GREEN), False: ("✗", RED)}.get(ok, ("○", GRAY))
            ttk.Label(row, text=mark, foreground=color, width=2).pack(side="left")
            ttk.Label(row, text=what).pack(side="left")
            ttk.Label(row, text=where, style="Muted.TLabel").pack(side="left", padx=8)
            ttk.Button(row, text="Test", command=lambda k=key: self.test_part(k)).pack(side="right")
            if message:
                ttk.Label(box, text=message, foreground=color, wraplength=640).pack(anchor="w", padx=(28, 0))
        restyle(self, PALETTE[app.cfg["ui"]["theme"]])

    def test_part(self, key):
        if self.testing:
            messagebox.showinfo("Test", "A test is already running.")
            return
        if key == "relaunch" and not messagebox.askyesno("Test", "This closes Roblox and opens TDS again. Go on?"):
            return
        app = self.app
        strat = app.home.current_strat()
        ctx = Context(app.cfg, log=app.log, dev=devlog.DevLog(app.cfg))
        self.testing = True
        what = next(p[1] for p in parttest.PARTS if p[0] == key)
        app.log(f"Testing: {what} (starts in 3 seconds, F8 stops)")

        def run():
            hotkeys = None
            try:
                hotkeys = runner.start_hotkeys(ctx)
            except Exception as err:  # no keyboard hook: the test still runs, only F8 is missing
                app.log(f"Stop key unavailable: {err}")
            try:
                # Roblox must be open first (except for the relaunch test, which opens it)
                ok, message = (True, "") if key in ("window", "relaunch") else parttest.run_part(ctx, "window", strat)
                if ok:
                    ok, message = parttest.run_part(ctx, key, strat, delay_ms=3000)
            finally:
                if hotkeys:
                    hotkeys.stop()
                ctx.dev.close()
            app.log(f"Test {what}: {'passed' if ok else 'failed'}: {message}")
            app.call(lambda: self.part_done(key, ok, message))

        threading.Thread(target=run, daemon=True, name=f"test-{key}").start()

    def part_done(self, key, ok, message):
        self.testing = False
        self.part_results[key] = (ok, message)
        self.refresh()

    def capture_row(self, box, name, what):
        row = ttk.Frame(box)
        row.pack(fill="x", pady=2)
        done = (config.TEMPLATES / name).exists()
        ttk.Label(row, text="✓" if done else "○", foreground=GREEN if done else GRAY, width=2).pack(side="left")
        ttk.Label(row, text=what).pack(side="left")
        ttk.Label(row, text=name, style="Muted.TLabel").pack(side="left", padx=8)
        ttk.Button(row, text="Retake" if done else "Capture",
                   command=lambda: capture_template(self.winfo_toplevel(), name, lambda _: self.app.refresh_pages())
                   ).pack(side="right")

    def route_row(self, box, name, what):
        ttk.Label(box, text=what).pack(anchor="w", pady=(6, 2))
        row = ttk.Frame(box)
        row.pack(fill="x")
        ok = self.app.cfg["ui"]["routes_ok"].get(name)
        ttk.Label(row, text="✓" if ok else "○", foreground=GREEN if ok else GRAY, width=2).pack(side="left")
        text = tk.StringVar(value=route_text(self.app.cfg["routes"][name]))
        ttk.Entry(row, textvariable=text, width=36).pack(side="left")

        def test():
            try:
                route = parse_route(text.get())
            except ValueError as err:
                messagebox.showerror("Walk", str(err))
                return
            test_walk(self.app, name, route)
        ttk.Button(row, text="Test walk", command=test).pack(side="left", padx=8)

    def pick_region(self, name):
        def done(box, _shot):
            try:
                self.app.cfg["regions"][name] = box_to_fraction(box)
            except Exception as err:
                messagebox.showerror("Screen area", f"Open Roblox first: {err}")
                return
            self.app.cfg["ui"]["regions_set"][name] = True
            config.save(self.app.cfg)
            self.refresh()
        drag_box(self.winfo_toplevel(), done)

    def recheck(self):
        self.app.tesseract = text_reading_ok()
        self.app.refresh_pages()

    def toggle_optional(self):
        self.show_optional = not self.show_optional
        self.refresh()


# ---------------------------------------------------------------- Settings page

class SettingsPage(ttk.Frame):
    KEYS = [("upgrade", "Upgrade tower"), ("sell", "Sell tower"), ("cancel", "Cancel placement")]

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        cfg = app.cfg
        body = ttk.Frame(scrollable(self), padding=24)
        body.pack(fill="both", expand=True)
        header(body, "Settings", "Changes apply when you press Save.")

        box = card(body)
        ttk.Label(box, text="Look", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        self.theme = tk.StringVar(value=cfg["ui"]["theme"])
        row = ttk.Frame(box)
        row.pack(anchor="w")
        for value, label in (("dark", "Dark"), ("light", "Light")):
            ttk.Radiobutton(row, text=label, value=value, variable=self.theme,
                            command=lambda: app.set_theme(self.theme.get())).pack(side="left", padx=(0, 16))

        box = card(body)
        ttk.Label(box, text="Keys", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        self.keys = {}
        grid = ttk.Frame(box)
        grid.pack(anchor="w")
        rows = [(("keys", k), label, cfg["keys"][k]) for k, label in self.KEYS]
        rows += [(("hotkeys", "stop"), "Stop the macro", cfg["hotkeys"]["stop"]),
                 (("hotkeys", "pause"), "Pause / resume", cfg["hotkeys"]["pause"])]
        for i, (path, label, value) in enumerate(rows):
            ttk.Label(grid, text=label).grid(row=i, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=value)
            ttk.Entry(grid, textvariable=var, width=10).grid(row=i, column=1, sticky="w", padx=12)
            self.keys[path] = var

        box = card(body)
        ttk.Label(box, text="After each match", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        self.flags = {}
        for name, label in (("use_restart", "Press Restart when playing the same strat again"),
                            ("use_play_again", "Otherwise press Play Again"),
                            ("check_map", "Check the map name when a match starts"),
                            ("auto_equip", "Equip the strat's towers automatically"),
                            ("collect_rewards", "Claim playtime rewards in the lobby")):
            var = tk.BooleanVar(value=cfg["options"][name])
            ttk.Checkbutton(box, text=label, variable=var).pack(anchor="w", pady=1)
            self.flags[name] = var

        box = card(body)
        ttk.Label(box, text="Online", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        ttk.Label(box, text="VIP server link (leave empty for public servers)").pack(anchor="w")
        self.vip = tk.StringVar(value=cfg["roblox"]["vip_link"])
        ttk.Entry(box, textvariable=self.vip).pack(fill="x", pady=(2, 10))
        ttk.Label(box, text="Discord webhook (posts each match result)").pack(anchor="w")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(2, 0))
        self.webhook = tk.StringVar(value=cfg["webhook"]["url"])
        ttk.Entry(row, textvariable=self.webhook, show="•").pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Send test", command=self.test_webhook).pack(side="left", padx=(8, 0))
        self.shot = tk.BooleanVar(value=cfg["webhook"]["screenshot"])
        ttk.Checkbutton(box, text="Attach a screenshot", variable=self.shot).pack(anchor="w", pady=(6, 0))

        box = card(body)
        ttk.Label(box, text="Party", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        self.party = tk.BooleanVar(value=cfg["party"]["enabled"])
        ttk.Checkbutton(box, text="Play with friends", variable=self.party).pack(anchor="w")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(6, 0))
        self.role = tk.StringVar(value=cfg["party"]["role"])
        ttk.Combobox(row, textvariable=self.role, values=["Host", "Member"], state="readonly", width=9).pack(side="left")
        self.members = tk.StringVar(value=cfg["party"]["members"])
        ttk.Label(row, text="Friends to invite (host):").pack(side="left", padx=(12, 6))
        ttk.Entry(row, textvariable=self.members).pack(side="left", fill="x", expand=True)

        box = card(body)
        ttk.Label(box, text="Phone control (Discord)", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        discord = cfg["discord"]
        self.discord_on = tk.BooleanVar(value=discord["enabled"])
        ttk.Checkbutton(box, text="Control the macro and get alerts from Discord", variable=self.discord_on).pack(anchor="w")
        grid = ttk.Frame(box)
        grid.pack(fill="x", pady=(6, 0))
        self.discord_fields = {}
        for i, (key, label) in enumerate((("token", "Bot token"), ("channel_id", "Channel ID"),
                                          ("user_id", "Your user ID"), ("summary_time", "Morning summary at"))):
            ttk.Label(grid, text=label).grid(row=i, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=discord[key])
            ttk.Entry(grid, textvariable=var, show="•" if key == "token" else "", width=40 if key != "summary_time" else 8
                      ).grid(row=i, column=1, sticky="w", padx=12)
            self.discord_fields[key] = var
        ttk.Button(box, text="Test", command=self.test_discord).pack(anchor="w", pady=(8, 4))
        ttk.Label(box, style="Muted.TLabel", wraplength=640, justify="left", text=(
            "How to set it up: 1) discord.com/developers, New Application, Bot, Reset Token, copy it here. "
            "2) On the same page turn on Message Content Intent. 3) OAuth2, URL Generator, tick 'bot' and the "
            "permissions View Channel, Send Messages, Attach Files, Read Message History, open the link and add "
            "the bot to your server. 4) In Discord, Settings, Advanced, turn on Developer Mode, then right-click "
            "the channel and your name to copy their IDs. Send !help in the channel.")).pack(anchor="w")

        box = card(body)
        self.advanced = tk.BooleanVar(value=cfg["ui"]["advanced"])
        ttk.Checkbutton(box, text="Show advanced pages (Developer, Moderation, Stats, All settings)",
                        variable=self.advanced).pack(anchor="w")

        ttk.Button(body, text="Save", style="Accent.TButton", command=self.save).pack(anchor="w", pady=(4, 0))

    def save(self):
        vip = self.vip.get().strip()
        try:
            recovery.launch_link(vip)
        except ValueError as err:
            messagebox.showerror("VIP server link", str(err))
            return
        cfg = self.app.cfg
        for (group, key), var in self.keys.items():
            value = var.get().strip().lower()
            if not value:
                messagebox.showerror("Keys", "Every key needs a value.")
                return
            cfg[group][key] = value
        for name, var in self.flags.items():
            cfg["options"][name] = var.get()
        cfg["roblox"]["vip_link"] = vip
        cfg["webhook"] = {"url": self.webhook.get().strip(), "screenshot": self.shot.get()}
        cfg["party"] = {"enabled": self.party.get(), "role": self.role.get(), "members": self.members.get()}
        discord = self.discord_settings()
        if isinstance(discord, str):
            messagebox.showerror("Phone control", discord)
            return
        cfg["discord"].update(discord)
        cfg["ui"]["theme"] = self.theme.get()
        cfg["ui"]["advanced"] = self.advanced.get()
        config.save(cfg)
        self.app.build_menu()
        self.app.restart_discord()
        messagebox.showinfo("Settings", "Saved")

    def discord_settings(self):
        """Form values for phone control, or an error message."""
        from tds import discordbot

        values = {key: var.get().strip() for key, var in self.discord_fields.items()}
        values["enabled"] = self.discord_on.get()
        for key, label in (("channel_id", "Channel ID"), ("user_id", "Your user ID")):
            if values[key] and not values[key].isdigit():
                return f"{label} is a number. In Discord, turn on Developer Mode and use Copy ID."
        try:
            discordbot.parse_time(values["summary_time"] or "08:00")
        except ValueError:
            return "Morning summary time must look like 08:00."
        if values["enabled"] and not (values["token"] and values["channel_id"] and values["user_id"]):
            return "Fill in the bot token, channel ID and your user ID, or untick phone control."
        return values

    def test_discord(self):
        from tds import discordbot

        values = self.discord_settings()
        if isinstance(values, str):
            messagebox.showerror("Phone control", values)
            return
        error = discordbot.test_connection({"discord": values})
        (messagebox.showerror if error else messagebox.showinfo)("Phone control", error or "Connected. Check your Discord channel.")

    def test_webhook(self):
        cfg = json.loads(json.dumps(self.app.cfg))
        cfg["webhook"]["url"] = self.webhook.get().strip()
        if not cfg["webhook"]["url"]:
            messagebox.showinfo("Discord", "Paste a webhook link first.")
            return
        error = runner.send_webhook(cfg, "TDS Macro test message")
        (messagebox.showerror if error else messagebox.showinfo)("Discord", error or "Sent")


# ---------------------------------------------------------------- Record tab

class RecordTab(ttk.Frame):
    FLAGS = [("autoSkip", "Auto skip waves"), ("autoChain", "Commander chain"), ("autoCaravan", "Caravan"),
             ("autoDropTheBeat", "DJ drop the beat"), ("abilitySpam", "Use all abilities"),
             ("moveEnabled", "Move camera at start")]

    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.recorder = None
        self.vars = {}

        form = ttk.Frame(self)
        form.pack(fill="x")
        fields = [("title", "Title"), ("author", "Author"), ("map", "Map"), ("difficulty", "Mode"),
                  ("requiredTowers", "Required towers"), ("modifiers", "Modifiers"),
                  ("chainInterval", "Chain interval (s)"), ("caravanInterval", "Caravan interval (s)"),
                  ("moveDirection", "Start move key"), ("moveDuration", "Start move ms")]
        defaults = {"difficulty": "Easy", "chainInterval": "10", "caravanInterval": "20",
                    "moveDirection": "W", "moveDuration": "0"}
        for index, (key, label) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=index // 2, column=(index % 2) * 2, sticky="w", padx=4, pady=2)
            var = tk.StringVar(value=defaults.get(key, ""))
            widget = (ttk.Combobox(form, textvariable=var, values=MODES) if key == "difficulty"
                      else ttk.Entry(form, textvariable=var))
            widget.grid(row=index // 2, column=(index % 2) * 2 + 1, sticky="ew", padx=4)
            self.vars[key] = var
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        flags = ttk.Frame(self)
        flags.pack(fill="x", pady=8)
        self.flags = {}
        for i, (name, label) in enumerate(self.FLAGS):
            var = tk.BooleanVar(value=name == "autoSkip")
            ttk.Checkbutton(flags, text=label, variable=var).grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 18), pady=2)
            self.flags[name] = var

        buttons = ttk.Frame(self)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Start recording", style="Accent.TButton", command=self.start).pack(side="left")
        ttk.Button(buttons, text="Stop and save", command=self.finish).pack(side="left", padx=4)
        keys = app.cfg["record_keys"]
        help_text = (f"While recording: pick a tower with its number key, hover the spot and press {keys['place']} to place.  "
                     f"Hover a tower: {keys['upgrade']} upgrade, {keys['sell']} sell, {keys['targets']} save its target.  "
                     f"{keys['autoskip']} toggles auto skip. {keys['stop']} finishes.")
        ttk.Label(self, text=help_text, style="Muted.TLabel", wraplength=700, justify="left").pack(anchor="w", pady=8)
        ttk.Label(self, text="Recorded steps").pack(anchor="w")
        self.steps = tk.Listbox(self, height=8)
        self.steps.pack(fill="both", expand=True, pady=(4, 0))

    def start(self):
        if self.recorder:
            return
        info = {k: self.vars[k].get().strip() for k in ("title", "author") if self.vars[k].get().strip()}
        settings = {k: self.vars[k].get().strip() for k in
                    ("map", "difficulty", "requiredTowers", "modifiers", "chainInterval", "caravanInterval",
                     "moveDirection", "moveDuration")}
        if not settings["map"]:
            messagebox.showwarning("Record", "Enter the map name first.")
            return
        for name, var in self.flags.items():
            settings[name] = ("1" if var.get() else "0") if name == "moveEnabled" else ("ON" if var.get() else "OFF")
        ctx = Context(self.app.cfg, log=self.app.log)
        self.steps.delete(0, "end")
        self.recorder = Recorder(ctx, info, settings, ask=self.app.ask,
                                 on_step=lambda text: self.app.call(lambda: self.steps.insert("end", text)))
        try:
            self.recorder.start()
        except Exception as err:
            self.recorder = None
            messagebox.showerror("Record", f"Could not start recording: {err}")
            return
        self.wait_for_finish()

    def wait_for_finish(self):
        if self.recorder and self.recorder.finished.is_set():
            self.finish()
        elif self.recorder:
            self.after(300, self.wait_for_finish)

    def finish(self):
        if not self.recorder:
            return
        strat = self.recorder.stop()
        self.recorder = None
        if not strat.steps:
            self.app.log("Nothing recorded")
            return
        name = re.sub(r"[^\w\- ]", "", strat.info.get("title") or strat.map) or "recorded"
        path = filedialog.asksaveasfilename(initialdir=config.STRATS, initialfile=f"{name}.strat",
                                            defaultextension=".strat", filetypes=[("Strat", "*.strat")])
        if path:
            S.save(strat, path)
            self.app.log(f"Saved {len(strat.steps)} steps to {path}")


# ---------------------------------------------------------------- Settings tab

class SettingsTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.vars = {}

        canvas = tk.Canvas(self, highlightthickness=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas, padding=8)
        body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        cfg = app.cfg
        self.section(body, "TDS keybinds")
        for name, value in cfg["keys"].items():
            self.row(body, ("keys", name), name, value)
        self.section(body, "Macro hotkeys")
        for name, value in cfg["hotkeys"].items():
            self.row(body, ("hotkeys", name), name, value)
        self.section(body, "Recording hotkeys (pynput format, e.g. <ctrl>+u)")
        for name, value in cfg["record_keys"].items():
            self.row(body, ("record_keys", name), name, value)
        self.section(body, "Options")
        for name, value in cfg["options"].items():
            if isinstance(value, bool):
                var = tk.BooleanVar(value=value)
                ttk.Checkbutton(body, text=name, variable=var).pack(anchor="w")
                self.vars[("options", name)] = var
            else:
                self.row(body, ("options", name), name, value)
        self.section(body, "Walk routes: [[key, ms], ...]")
        for name, value in cfg["routes"].items():
            self.row(body, ("routes", name), name, json.dumps(value), button=("Test", lambda n=name: self.test_route(n)))
        self.row(body, ("e_hold_ms",), "E hold ms", cfg["e_hold_ms"])
        self.section(body, "Screen regions: [x, y, w, h] as fractions of the Roblox window")
        for name, value in cfg["regions"].items():
            self.row(body, ("regions", name), name, json.dumps(value),
                     button=("Pick", lambda n=name: self.pick_region(n)))
        self.row(body, ("map_changed_color",), "Map changed color (hex)", cfg["map_changed_color"])
        self.row(body, ("unfocus",), "Unfocus click [x, y]", json.dumps(cfg["unfocus"]))
        self.section(body, "Words to look for: [\"word\", \"two words\"] (used when there is no screenshot)")
        for name, value in cfg["text_targets"].items():
            self.row(body, ("text_targets", name), name, json.dumps(value))
        self.section(body, "Timeouts (seconds)")
        for name, value in cfg["timeouts"].items():
            self.row(body, ("timeouts", name), name, value)

        self.section(body, "Templates")
        self.template_list = ttk.Treeview(body, columns=("status", "what"), height=12)
        self.template_list.heading("#0", text="File")
        self.template_list.heading("status", text="Status")
        self.template_list.heading("what", text="What to capture")
        self.template_list.column("status", width=80)
        self.template_list.column("what", width=320)
        self.template_list.pack(fill="x")
        tbuttons = ttk.Frame(body)
        tbuttons.pack(fill="x", pady=4)
        ttk.Button(tbuttons, text="Capture selected", command=self.capture_selected).pack(side="left")
        ttk.Button(tbuttons, text="Capture custom (maps/, modes/, dj/)", command=self.capture_custom).pack(side="left", padx=4)
        self.refresh_templates()

        ttk.Button(body, text="Save settings", command=self.save).pack(anchor="w", pady=10)
        self.loaded = {path: var.get() for path, var in self.vars.items()}

    def section(self, body, text):
        ttk.Label(body, text=text, font=("", 10, "bold")).pack(anchor="w", pady=(10, 2))

    def row(self, body, path, label, value, button=None):
        frame = ttk.Frame(body)
        frame.pack(fill="x", pady=1)
        ttk.Label(frame, text=label, width=24).pack(side="left")
        var = tk.StringVar(value=value)
        ttk.Entry(frame, textvariable=var, width=46).pack(side="left")
        if button:
            ttk.Button(frame, text=button[0], command=button[1]).pack(side="left", padx=4)
        self.vars[path] = var

    def build(self):
        """Form -> settings dict, keeping each value's type. Raises ValueError on bad input."""
        cfg = json.loads(json.dumps(self.app.cfg))
        for path, var in self.vars.items():
            if var.get() == self.loaded[path]:
                continue  # untouched here; keep what other tabs saved since
            parent = cfg
            for key in path[:-1]:
                parent = parent[key]
            current, value = parent[path[-1]], var.get()
            if isinstance(current, bool):
                parent[path[-1]] = bool(value)
            elif isinstance(current, (list, dict)):
                parent[path[-1]] = json.loads(value)
            elif isinstance(current, (int, float)):
                parent[path[-1]] = float(value) if "." in str(value) else int(value)
            else:
                parent[path[-1]] = str(value).strip()
        for name, route in cfg["routes"].items():
            if not all(isinstance(s, list) and len(s) == 2 and isinstance(s[1], int) and s[1] >= 0 for s in route):
                raise ValueError(f'Route {name} must look like [["w", 500], ["a", 300]]')
        for name, words in cfg["text_targets"].items():
            if not (isinstance(words, list) and words and all(isinstance(w, str) and w.strip() for w in words)):
                raise ValueError(f'Words for {name} must look like ["ready"] or ["play again", "replay"]')
        for name, region in cfg["regions"].items():
            if len(region) != 4 or not all(0 <= v <= 1 for v in region):
                raise ValueError(f"Region {name} needs 4 numbers from 0 to 1")
        return cfg

    def save(self):
        try:
            cfg = self.build()
        except (ValueError, TypeError) as err:
            messagebox.showerror("Bad setting", str(err))
            return
        self.app.cfg.update(cfg)  # no clear(): a running macro shares this dict
        config.save(cfg)
        self.loaded = {path: var.get() for path, var in self.vars.items()}
        messagebox.showinfo("Settings", "Saved")

    def test_route(self, name):
        try:
            route = json.loads(self.vars[("routes", name)].get())
        except ValueError as err:
            messagebox.showerror("Route", str(err))
            return
        if not messagebox.askokcancel("Test route", f"Walk {route} in Roblox? It starts 3 seconds after OK."):
            return
        cfg = json.loads(json.dumps(self.app.cfg))
        cfg["routes"][name] = route
        ctx = Context(cfg, log=self.app.log)

        def run():
            try:
                ctx.sleep(3000)
                ctx.focus()
                ctx.walk(name)
                self.app.log(f"Route {name} done")
            except Exception as err:
                self.app.log(f"Route test failed: {err}")

        threading.Thread(target=run, daemon=True).start()

    def pick_region(self, name):
        def done(box, _shot):
            try:
                self.vars[("regions", name)].set(json.dumps(box_to_fraction(box)))
            except Exception as err:
                messagebox.showerror("Region", f"Open Roblox first: {err}")

        drag_box(self.winfo_toplevel(), done)

    def refresh_templates(self):
        self.template_list.delete(*self.template_list.get_children())
        for name, what in TEMPLATES:
            status = "ok" if (config.TEMPLATES / name).exists() else "missing"
            self.template_list.insert("", "end", iid=name, text=name, values=(status, what))

    def capture_selected(self):
        selection = self.template_list.selection()
        if not selection:
            messagebox.showinfo("Templates", "Select a template in the list first.")
            return

        def saved(path):
            self.app.log(f"Saved {path}")
            self.refresh_templates()

        capture_template(self.winfo_toplevel(), selection[0], saved)

    def capture_custom(self):
        name = simpledialog.askstring("Template", "File name, e.g. maps/Crossroads.png, modes/Easy.png, dj/red.png:", parent=self)
        if not name:
            return
        name = name.strip().replace("\\", "/")
        if not name.endswith(".png") or ".." in name or name.startswith("/") or ":" in name:
            messagebox.showerror("Template", "Use a relative .png name inside templates/.")
            return
        capture_template(self.winfo_toplevel(), name, lambda path: self.app.log(f"Saved {path}"))


# ---------------------------------------------------------------- Developer tab

class DeveloperTab(ttk.Frame):
    FLAGS = [("enabled", "Developer mode (record what the macro sees and does)"),
             ("every_step_shots", "Screenshot before and after every strat step"),
             ("record_video", "Record video of matches and lobby visits"),
             ("auto_tune", "Auto-tune settings and templates after each session"),
             ("auto_upload", "Upload the session to GitHub when it ends")]
    FIELDS = [("heartbeat_s", "Heartbeat screenshot every (s)"), ("video_fps", "Video frames per second"),
              ("video_budget_mb", "Video size limit per session (MB)"), ("repo", "GitHub repo (owner/name)"),
              ("branch", "Upload branch"), ("token", "GitHub token (Contents: read and write)")]

    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        dev = app.cfg["dev"]
        self.flags, self.fields = {}, {}
        for key, label in self.FLAGS:
            var = tk.BooleanVar(value=dev[key])
            ttk.Checkbutton(self, text=label, variable=var).pack(anchor="w")
            self.flags[key] = var
        form = ttk.Frame(self)
        form.pack(fill="x", pady=6)
        for row, (key, label) in enumerate(self.FIELDS):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=1)
            var = tk.StringVar(value=dev[key])
            ttk.Entry(form, textvariable=var, width=50, show="*" if key == "token" else "").grid(row=row, column=1, sticky="w")
            self.fields[key] = var
        row = len(self.FIELDS)
        ttk.Label(form, text="Locked templates (comma separated)").grid(row=row, column=0, sticky="w", padx=4)
        self.locked = tk.StringVar(value=", ".join(dev["locked_templates"]))
        ttk.Entry(form, textvariable=self.locked, width=50).grid(row=row, column=1, sticky="w")
        ttk.Label(form, text="Dev logs folder (empty = devlogs/)").grid(row=row + 1, column=0, sticky="w", padx=4)
        self.folder = tk.StringVar(value=dev.get("folder", ""))
        folder_row = ttk.Frame(form)
        folder_row.grid(row=row + 1, column=1, sticky="w")
        ttk.Entry(folder_row, textvariable=self.folder, width=36).pack(side="left")
        ttk.Button(folder_row, text="Browse", command=self.browse_folder).pack(side="left", padx=2)
        ttk.Button(folder_row, text="New folder", command=self.new_folder).pack(side="left")

        buttons = ttk.Frame(self)
        buttons.pack(fill="x", pady=4)
        for text, command in (("Save", self.save), ("Test upload", self.test_upload),
                              ("Upload last session", self.upload_last), ("Revert last tune", self.revert),
                              ("Open devlogs folder", self.open_folder),
                              ("Share debug logs with the developer", self.share_debug)):
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=2)

        ttk.Label(self, text="Template candidates (the game UI may have changed)", font=("", 10, "bold")).pack(anchor="w", pady=(10, 2))
        panel = ttk.Frame(self)
        panel.pack(fill="x")
        self.candidates = tk.Listbox(panel, height=5, width=40)
        self.candidates.pack(side="left")
        self.candidates.bind("<<ListboxSelect>>", lambda _: self.preview())
        self.current_img = ttk.Label(panel, text="current")
        self.current_img.pack(side="left", padx=8)
        self.candidate_img = ttk.Label(panel, text="candidate")
        self.candidate_img.pack(side="left", padx=8)
        cbuttons = ttk.Frame(self)
        cbuttons.pack(fill="x", pady=4)
        ttk.Button(cbuttons, text="Accept", command=self.accept).pack(side="left", padx=2)
        ttk.Button(cbuttons, text="Reject", command=self.reject).pack(side="left", padx=2)
        ttk.Button(cbuttons, text="Refresh", command=self.refresh_candidates).pack(side="left", padx=2)

        ttk.Label(self, wraplength=820, justify="left", text=(
            "Privacy: shots and video contain only the Roblox window, but your username, chat and other players "
            "can appear. Upload only to a private repo. The token and webhook URL are removed from every upload. "
            "To get code fixes from the logs, open a Claude session on this repo and say 'check the devlogs'.")).pack(anchor="w", pady=8)
        self.refresh_candidates()

    def build(self):
        dev = dict(self.app.cfg["dev"])
        for key, var in self.flags.items():
            dev[key] = var.get()
        for key, var in self.fields.items():
            value = var.get().strip()
            dev[key] = (float(value) if key == "heartbeat_s" else int(value)) if key in ("heartbeat_s", "video_fps", "video_budget_mb") else value
        dev["locked_templates"] = [t.strip() for t in self.locked.get().split(",") if t.strip()]
        dev["folder"] = self.folder.get().strip()
        if dev["folder"]:
            try:
                devlog.check_writable(dev["folder"])
            except OSError as err:
                raise ValueError(f"Cannot write to the dev logs folder: {err}") from None
        if not devlog.REPO_RE.match(dev["repo"]):
            raise ValueError("Repo must look like owner/name")
        return dev

    def save(self):
        try:
            self.app.cfg["dev"] = self.build()
        except ValueError as err:
            messagebox.showerror("Developer", str(err))
            return
        config.save(self.app.cfg)
        messagebox.showinfo("Developer", "Saved")

    def share_debug(self):
        session = devlog.latest_session(devlog.logs_folder(self.app.cfg))
        if session is None:
            messagebox.showinfo("Share debug logs", "No dev log sessions yet. Turn on Developer mode and play a match first.")
            return
        if not ensure_terms(self.app):
            return
        if not messagebox.askyesno("Share debug logs", (
                f"Share {session.name} with the developer?\n\n"
                "The screenshots and logs will be PUBLIC in the community repo on GitHub. They can show your "
                "Roblox username, chat and other players. Video is not included. Your tokens and webhook are removed.\n\n"
                "Do you agree to share it publicly?")):
            return
        cfg = self.app.cfg
        api = community.Api(cfg["community"]["repo"], community.token_for(cfg))
        staging = devlog.logs_folder(cfg) / "staging"

        def work():
            report, result = community.share_debug(api, session, community.upload_id(), staging, open_browser=webbrowser.open)
            if result is None:
                return "Blocked by the safety scan:\n" + report.text()
            if result[0] == "uploaded":
                return f"Shared {session.name}"
            open_path(result[2])
            return f"Drag the file from the opened folder into the GitHub page to finish sharing.\n{result[1]}"
        self.in_background(work, "Share debug logs")

    def browse_folder(self):
        folder = filedialog.askdirectory(title="Dev logs folder", mustexist=False,
                                         initialdir=self.folder.get() or str(devlog.DEVLOGS.parent))
        if folder:
            self.folder.set(folder)

    def new_folder(self):
        parent = filedialog.askdirectory(title="Create the new folder inside", mustexist=True)
        if not parent:
            return
        name = simpledialog.askstring("New folder", "Folder name:", parent=self)
        if not name or not re.fullmatch(r"[\w .-]+", name) or name.strip(". ") == "":
            if name:
                messagebox.showerror("New folder", "Use letters, numbers, spaces, dots, dashes or underscores.")
            return
        try:
            folder = devlog.check_writable(Path(parent) / name.strip())
        except OSError as err:
            messagebox.showerror("New folder", str(err))
            return
        self.folder.set(str(folder))

    def in_background(self, work, done_title):
        def run():
            try:
                message = work() or "Done"
            except Exception as err:
                message = f"Failed: {err}"
            self.app.log(f"{done_title}: {message}")
            self.app.call(lambda: messagebox.showinfo(done_title, message))
        threading.Thread(target=run, daemon=True).start()

    def test_upload(self):
        try:
            dev = self.build()
            uploader = devlog.Uploader(dev["repo"], dev["branch"], dev["token"])
        except ValueError as err:
            messagebox.showerror("Test upload", str(err))
            return

        def work():
            uploader.ensure_branch()
            uploader.put("devlogs/test.txt", b"TDS Macro test upload\n", "Dev log test upload")
            return f"Wrote devlogs/test.txt to {dev['repo']} branch {dev['branch']}"
        self.in_background(work, "Test upload")

    def upload_last(self):
        session = devlog.latest_session(devlog.logs_folder(self.app.cfg))
        if session is None:
            messagebox.showinfo("Upload", "No dev log sessions yet.")
            return
        cfg = json.loads(json.dumps(self.app.cfg))
        try:
            cfg["dev"] = self.build()
        except ValueError as err:
            messagebox.showerror("Upload", str(err))
            return
        self.in_background(lambda: devlog.upload_session(cfg, session, log=self.app.log) or f"Uploaded {session.name}", "Upload")

    def revert(self):
        messagebox.showinfo("Revert", tuner.revert_last_tune(self.app.cfg))
        self.refresh_candidates()

    def open_folder(self):
        folder = devlog.logs_folder(self.app.cfg)
        folder.mkdir(parents=True, exist_ok=True)
        open_path(folder)

    def refresh_candidates(self):
        self.items = tuner.list_candidates()
        self.candidates.delete(0, "end")
        for item in self.items:
            self.candidates.insert("end", f"{item['template']}  ({item['why']})")

    def selected(self):
        selection = self.candidates.curselection()
        return self.items[selection[0]]["template"] if selection else None

    def preview(self):
        template = self.selected()
        if not template:
            return
        current = config.TEMPLATES / template
        candidate = config.TEMPLATES / "candidates" / f"{devlog.safe_name(template)}.png"
        self.images = []
        for label, path in ((self.current_img, current), (self.candidate_img, candidate)):
            if path.exists():
                image = tk.PhotoImage(file=str(path))
                self.images.append(image)  # keep a reference or Tk drops the picture
                label.configure(image=image, text="")
            else:
                label.configure(image="", text="(none)")

    def accept(self):
        template = self.selected()
        if template:
            tuner.accept_candidate(template)
            self.app.log(f"Accepted new template {template}")
            self.refresh_candidates()

    def reject(self):
        template = self.selected()
        if template:
            tuner.reject_candidate(template)
            self.refresh_candidates()


# ---------------------------------------------------------------- Community tab

class CommunityTab(ttk.Frame):
    COLUMNS = ("name", "map", "mode", "author", "uploader", "rating", "comments", "templates")

    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.uploads = []
        self.feedback = None
        self.my_id = community.upload_id()

        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text=f"Your uploader ID: {self.my_id}").pack(side="left")
        ttk.Button(top, text="Copy", command=self.copy_id).pack(side="left", padx=4)
        ttk.Label(top, text="Trusted IDs (images skip the scan)").pack(side="left", padx=(16, 4))
        self.trusted = tk.StringVar(value=", ".join(app.cfg["community"]["trusted_ids"]))
        ttk.Entry(top, textvariable=self.trusted, width=30).pack(side="left")
        ttk.Button(top, text="Save", command=self.save_trusted).pack(side="left", padx=4)

        self.table = ttk.Treeview(self, columns=self.COLUMNS, show="headings", height=10)
        for column in self.COLUMNS:
            self.table.heading(column, text=column.title())
            self.table.column(column, width=95)
        self.table.pack(fill="both", expand=True, pady=6)
        self.table.bind("<<TreeviewSelect>>", lambda _: self.load_feedback())

        buttons = ttk.Frame(self)
        buttons.pack(fill="x")
        for text, command in (("Refresh", self.refresh), ("Download", self.download), ("Upload", self.upload),
                              ("Scan a file", self.scan_file), ("Open quarantine", self.open_quarantine)):
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=2)
        ttk.Button(buttons, text="Delete my uploads", command=self.delete_mine).pack(side="right", padx=2)
        ttk.Button(buttons, text="Terms", command=lambda: terms_dialog(app, community.TERMS)).pack(side="right", padx=2)

        lower = ttk.Frame(self)
        lower.pack(fill="both", expand=True, pady=6)
        self.comments = ScrolledText(lower, height=8, state="disabled", wrap="word")
        self.comments.pack(side="left", fill="both", expand=True)
        actions = ttk.Frame(lower)
        actions.pack(side="left", fill="y", padx=6)
        self.stars = tk.IntVar(value=5)
        ttk.Spinbox(actions, from_=1, to=5, width=4, textvariable=self.stars).pack(anchor="w")
        ttk.Button(actions, text="Rate", command=self.rate).pack(fill="x", pady=1)
        self.text = tk.StringVar()
        ttk.Entry(actions, textvariable=self.text, width=28).pack(fill="x", pady=1)
        ttk.Button(actions, text="Comment", command=self.comment).pack(fill="x", pady=1)
        self.reason = tk.StringVar(value=community.REPORT_REASONS[0])
        ttk.Combobox(actions, textvariable=self.reason, values=community.REPORT_REASONS, state="readonly").pack(fill="x", pady=(8, 1))
        ttk.Button(actions, text="Report", command=self.report).pack(fill="x")

    def api(self):
        cfg = self.app.cfg
        return community.Api(cfg["community"]["repo"], community.token_for(cfg))

    def copy_id(self):
        self.clipboard_clear()
        self.clipboard_append(self.my_id)

    def save_trusted(self):
        ids = [t.strip() for t in self.trusted.get().split(",") if t.strip()]
        if not all(re.fullmatch(r"[0-9a-f]{12}", t) for t in ids):
            messagebox.showerror("Trusted IDs", "Uploader IDs are 12 characters, 0-9 and a-f.")
            return
        self.app.cfg["community"]["trusted_ids"] = ids
        config.save(self.app.cfg)
        messagebox.showinfo("Trusted IDs", "Saved")

    def background(self, work, done):
        def run():
            try:
                result = work()
            except Exception as err:
                message = str(err)  # err is cleared when the except block ends
                self.app.call(lambda: messagebox.showerror("Community", message))
                return
            self.app.call(lambda: done(result))
        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        api = self.api()

        def work():
            uploads = community.list_uploads(api)
            for upload in uploads:
                upload["feedback"] = community.get_feedback(api, upload["issue"], upload["meta"].get("github_user", ""))
            return uploads

        def done(uploads):
            self.uploads = uploads
            self.table.delete(*self.table.get_children())
            trusted = self.app.cfg["community"]["trusted_ids"]
            for index, u in enumerate(uploads):
                meta, fb = u["meta"], u["feedback"]
                self.table.insert("", "end", iid=str(index), values=(
                    meta.get("title", u["name"]), meta.get("map", ""), meta.get("mode", ""), meta.get("author", ""),
                    u["id"] + (" (trusted)" if u["id"] in trusted else ""),
                    f"{fb['average']} ({fb['ratings']})" if fb["average"] else "-", len(fb["comments"]),
                    "yes" if any(f.startswith("templates/") for f in u["files"]) else "no"))
        self.background(work, done)

    def selected(self):
        selection = self.table.selection()
        return self.uploads[int(selection[0])] if selection else None

    def load_feedback(self):
        upload = self.selected()
        self.comments.configure(state="normal")
        self.comments.delete("1.0", "end")
        if upload:
            for c in upload.get("feedback", {}).get("comments", []):
                self.comments.insert("end", f"{c['user']} ({c['date']}):\n{c['body']}\n\n")  # plain text only
        self.comments.configure(state="disabled")

    def download(self):
        upload = self.selected()
        if not upload:
            messagebox.showinfo("Download", "Select an upload first.")
            return
        api, trusted = self.api(), self.app.cfg["community"]["trusted_ids"]
        strats_dir, templates_dir = config.STRATS, config.TEMPLATES

        def done(result):
            status, report, files = result
            if status == "saved":
                messagebox.showinfo("Download", f"Saved to strats/community.\n\n{report.text()}")
            elif status == "quarantined":
                messagebox.showerror("Blocked by the safety scan", f"Moved to strats/quarantine.\n\n{report.text()}")
            elif messagebox.askyesno("Safety scan warnings", report.text() + "\n\nKeep it?"):
                community.save_upload(upload, files, strats_dir, templates_dir)
        self.background(lambda: community.download(api, upload, strats_dir, templates_dir, trusted), done)

    def upload(self):
        if not ensure_terms(self.app):
            return
        path = filedialog.askopenfilename(initialdir=config.STRATS, filetypes=[("Strat", "*.strat")])
        if not path:
            return
        templates = filedialog.askopenfilenames(title="Templates to include (optional, Cancel for none)",
                                                initialdir=config.TEMPLATES, filetypes=[("PNG", "*.png")])
        try:
            report, name, package = community.prepare_upload(path, templates, config.TEMPLATES, self.my_id)
        except ValueError as err:
            messagebox.showerror("Upload", f"Templates must come from the templates folder: {err}")
            return
        if report.level == scanner.DANGER:
            messagebox.showerror("Blocked by the safety scan", report.text())
            return
        if report.level == scanner.WARNING and not messagebox.askyesno("Safety scan warnings", report.text() + "\n\nUpload anyway?"):
            return
        api, folder = self.api(), f"community/{self.my_id}/{name}"
        staging = config.STRATS / "staging"

        def done(result):
            if result[0] == "uploaded":
                messagebox.showinfo("Upload", f"Uploaded {name}.")
            else:
                open_path(result[2])
                messagebox.showinfo("Upload", "Drag every file from the opened folder into the GitHub page, "
                                    "then press 'Propose changes'. A moderator reviews it after the safety check.")
        self.background(lambda: community.publish(api, folder, package, staging, webbrowser.open), done)

    def scan_file(self):
        path = filedialog.askopenfilename(filetypes=[("Strat or image", "*.strat *.txt *.png *.jpg *.zip"), ("All", "*.*")])
        if path:
            report, _ = scanner.scan_file(path)
            (messagebox.showerror if report.level == scanner.DANGER else messagebox.showinfo)("Scan", report.text())

    def open_quarantine(self):
        folder = config.STRATS / "quarantine"
        folder.mkdir(parents=True, exist_ok=True)
        open_path(folder)

    def post(self, action):
        upload = self.selected()
        if not upload:
            messagebox.showinfo("Community", "Select an upload first.")
            return
        if not ensure_terms(self.app):
            return
        api = self.api()

        def done(result):
            if result[0] == "browser":
                webbrowser.open(result[1])
            else:
                self.refresh()
        self.background(lambda: action(api, upload), done)

    def delete_mine(self):
        if not messagebox.askyesno("Delete my uploads", (
                f"Remove all strats and shared debug logs of uploader ID {self.my_id}?\n\n"
                "This opens a GitHub issue. Auto-mod removes them when your GitHub account made those uploads; "
                "otherwise a moderator decides. Ratings and comments you made stay; you can delete those on GitHub.")):
            return
        api = self.api()

        def done(result):
            if result[0] == "browser":
                webbrowser.open(result[1])  # no token: the user submits the prefilled issue themselves
            else:
                messagebox.showinfo("Delete my uploads", "Request sent. Auto-mod answers on the issue within a few minutes.")
        self.background(lambda: community.request_delete(api, self.my_id), done)

    def rate(self):
        self.post(lambda api, u: community.rate(api, u["key"], self.stars.get(), self.text.get(), u["issue"]))

    def comment(self):
        self.post(lambda api, u: community.comment(api, u["key"], self.text.get(), u["issue"]))

    def report(self):
        self.post(lambda api, u: community.report_upload(api, u["key"], self.reason.get(), self.text.get(), u["issue"]))


# ---------------------------------------------------------------- Moderation tab

class ModerationTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.queue, self.reports = [], []
        top = ttk.Frame(self)
        top.pack(fill="x")
        self.status = ttk.Label(top, text="Press Check access to load the moderation tools.")
        self.status.pack(side="left")
        ttk.Button(top, text="Check access / Refresh", command=self.refresh).pack(side="right")

        ttk.Label(self, text="Review queue (pull requests)", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        self.prs = tk.Listbox(self, height=6)
        self.prs.pack(fill="x")
        self.prs.bind("<<ListboxSelect>>", lambda _: self.show_pr())
        pr_buttons = ttk.Frame(self)
        pr_buttons.pack(fill="x")
        ttk.Button(pr_buttons, text="Approve and merge", command=self.merge).pack(side="left", padx=2)
        ttk.Button(pr_buttons, text="Reject", command=self.reject).pack(side="left", padx=2)

        ttk.Label(self, text="Reported uploads", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        self.reported = tk.Listbox(self, height=5)
        self.reported.bind("<<ListboxSelect>>", lambda _: self.load_comments())
        self.reported.pack(fill="x")
        r_buttons = ttk.Frame(self)
        r_buttons.pack(fill="x")
        ttk.Button(r_buttons, text="Remove upload", command=self.remove).pack(side="left", padx=2)
        ttk.Button(r_buttons, text="Unhide", command=self.unhide).pack(side="left", padx=2)
        ttk.Button(r_buttons, text="Lock comments", command=self.lock).pack(side="left", padx=2)
        self.issue_comments = []
        self.comment_list = tk.Listbox(self, height=4)
        self.comment_list.pack(fill="x")
        ttk.Button(self, text="Delete comment (teaches auto-mod)", command=self.delete_comment).pack(anchor="w")

        ttk.Label(self, text="Learned words (auto-mod)", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        self.words = []
        self.word_list = tk.Listbox(self, height=5)
        self.word_list.pack(fill="x")
        w_buttons = ttk.Frame(self)
        w_buttons.pack(fill="x")
        ttk.Button(w_buttons, text="Accept (block)", command=self.accept_word).pack(side="left", padx=2)
        ttk.Button(w_buttons, text="Reject / Undo (allow)", command=self.reject_word).pack(side="left", padx=2)

        bans = ttk.Frame(self)
        bans.pack(fill="x", pady=(8, 0))
        ttk.Label(bans, text="Ban").pack(side="left")
        self.ban_kind = tk.StringVar(value="users")
        ttk.Combobox(bans, textvariable=self.ban_kind, values=["users", "ids"], width=6, state="readonly").pack(side="left", padx=2)
        self.ban_value = tk.StringVar()
        ttk.Entry(bans, textvariable=self.ban_value, width=20).pack(side="left", padx=2)
        self.ban_reason = tk.StringVar()
        ttk.Entry(bans, textvariable=self.ban_reason, width=26).pack(side="left", padx=2)
        ttk.Button(bans, text="Ban", command=self.ban).pack(side="left", padx=2)
        ttk.Button(bans, text="Unban", command=self.unban).pack(side="left", padx=2)
        ttk.Label(bans, text="Block token").pack(side="left", padx=(12, 2))
        self.block_token = tk.StringVar(value=app.cfg["community"]["block_token"])
        ttk.Entry(bans, textvariable=self.block_token, width=16, show="*").pack(side="left")

        rules = ttk.Frame(self)
        rules.pack(fill="x", pady=(8, 0))
        ttk.Label(rules, text="Auto-mod rules (JSON)").pack(anchor="w")
        self.rules = tk.Text(rules, height=6)
        self.rules.pack(fill="x")
        ttk.Button(rules, text="Save rules", command=self.save_rules).pack(anchor="w", pady=2)

        self.detail = ScrolledText(self, height=6, state="disabled")
        self.detail.pack(fill="both", expand=True, pady=4)

    def api(self):
        cfg = self.app.cfg
        return community.Api(cfg["community"]["repo"], community.token_for(cfg))

    def moderator(self):
        return "app-moderator"

    def background(self, work, done=None):
        def run():
            try:
                result = work()
            except Exception as err:
                message = str(err)  # err is cleared when the except block ends
                self.app.call(lambda: messagebox.showerror("Moderation", message))
                return
            if done:
                self.app.call(lambda: done(result))
        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        api = self.api()
        trusted = self.app.cfg["community"]["trusted_ids"]
        block_token = self.block_token.get().strip()

        def work():
            if not moderation.can_moderate(api):
                return None
            blocked = moderation.apply_pending_blocks(api, block_token)
            return (moderation.review_queue(api, trusted), moderation.reports(api), moderation.get_rules(api), blocked,
                    moderation.learned_words(api))

        def done(result):
            if result is None:
                self.status.configure(text="No moderation access: the community token needs push access on the repo.")
                return
            self.queue, self.reports, rules, blocked, learned = result
            self.words = ([(p, e, "suggested" if level == "suggest" else "waiting for daily limit")
                           for p, e, level in learned["suggested"]]
                          + [(p, e, "auto-blocked") for p, e in learned["blocked"]])
            self.word_list.delete(0, "end")
            for phrase, entry, status in self.words:
                self.word_list.insert("end", f"{phrase}  [{status}]  removed {entry.get('bad', '?')}, "
                                             f"kept {entry.get('good', '?')}, users {len(entry.get('users', []))}")
            self.status.configure(text=f"{len(self.queue)} pull requests, {len(self.reports)} reported"
                                       + (f", blocked {', '.join(blocked)}" if blocked else ""))
            self.prs.delete(0, "end")
            for item in self.queue:
                self.prs.insert("end", f"#{item['number']} {item['title']} by {item['user']}  "
                                       f"[scan {item['report'].level}, CI {item['ci']}]")
            self.reported.delete(0, "end")
            for issue in self.reports:
                self.reported.insert("end", f"{issue['title']}  ({issue.get('comments', 0)} comments)")
            self.rules.delete("1.0", "end")
            self.rules.insert("end", json.dumps(rules, indent=2))
        self.background(work, done)

    def show_pr(self):
        selection = self.prs.curselection()
        if not selection:
            return
        item = self.queue[selection[0]]
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", f"Uploader ID: {item['upload_id']}\nFiles: {', '.join(item['files'])}\n\n{item['report'].text()}")
        self.detail.configure(state="disabled")

    def chosen(self, listbox, items):
        selection = listbox.curselection()
        return items[selection[0]] if selection else None

    def merge(self):
        item = self.chosen(self.prs, self.queue)
        if item:
            self.background(lambda: moderation.merge_pr(self.api(), item, self.moderator()), lambda _: self.refresh())

    def reject(self):
        item = self.chosen(self.prs, self.queue)
        reason = item and simpledialog.askstring("Reject", "Reason:", parent=self)
        if reason:
            self.background(lambda: moderation.close_pr(self.api(), item["number"], reason, self.moderator()),
                            lambda _: self.refresh())

    def remove(self):
        issue = self.chosen(self.reported, self.reports)
        reason = issue and simpledialog.askstring("Remove upload", "Reason:", parent=self)
        if reason:
            self.background(lambda: moderation.remove_upload(self.api(), issue["title"], reason, self.moderator(), issue),
                            lambda _: self.refresh())

    def unhide(self):
        issue = self.chosen(self.reported, self.reports)
        if issue:
            self.background(lambda: moderation.unhide(self.api(), issue["number"], self.moderator()), lambda _: self.refresh())

    def lock(self):
        issue = self.chosen(self.reported, self.reports)
        if issue:
            self.background(lambda: moderation.lock_issue(self.api(), issue["number"], self.moderator()), lambda _: self.refresh())

    def ban(self):
        kind, value, reason = self.ban_kind.get(), self.ban_value.get().strip(), self.ban_reason.get().strip()
        if not value or not reason:
            messagebox.showinfo("Ban", "Enter who to ban and a reason.")
            return
        self.app.cfg["community"]["block_token"] = self.block_token.get().strip()
        config.save(self.app.cfg)
        self.background(lambda: moderation.ban(self.api(), kind, value, reason, self.moderator(), self.block_token.get().strip()),
                        lambda entry: messagebox.showinfo("Ban", f"Banned {value}" + (" and blocked the account" if entry.get("blocked") else "")))

    def unban(self):
        kind, value = self.ban_kind.get(), self.ban_value.get().strip()
        if value:
            self.background(lambda: moderation.unban(self.api(), kind, value, self.moderator(), self.block_token.get().strip()),
                            lambda found: messagebox.showinfo("Unban", f"Unbanned {value}" if found else f"{value} was not banned"))

    def load_comments(self):
        issue = self.chosen(self.reported, self.reports)
        if not issue:
            return
        api = self.api()

        def done(comments):
            self.issue_comments = comments or []
            self.comment_list.delete(0, "end")
            for c in self.issue_comments:
                self.comment_list.insert("end", f"{c['user']['login']}: {(c['body'] or '')[:120]}")
        self.background(lambda: api.json("GET", f"/issues/{issue['number']}/comments", params={"per_page": 100}), done)

    def delete_comment(self):
        selection = self.comment_list.curselection()
        if not selection:
            return
        c = self.issue_comments[selection[0]]
        comment = {"id": c["id"], "body": c["body"], "user": c["user"]["login"]}
        self.background(lambda: moderation.delete_comment(self.api(), comment, self.moderator(), "moderator"),
                        lambda _: self.load_comments())

    def accept_word(self):
        word = self.chosen(self.word_list, self.words)
        if word:
            self.background(lambda: moderation.accept_word(self.api(), word[0], self.moderator()), lambda _: self.refresh())

    def reject_word(self):
        word = self.chosen(self.word_list, self.words)
        if word:
            self.background(lambda: moderation.reject_word(self.api(), word[0], self.moderator()), lambda _: self.refresh())

    def save_rules(self):
        try:
            rules = json.loads(self.rules.get("1.0", "end"))
            if not isinstance(rules, dict):
                raise ValueError("rules must be a JSON object")
        except ValueError as err:
            messagebox.showerror("Rules", str(err))
            return
        self.background(lambda: moderation.save_rules(self.api(), rules, self.moderator()),
                        lambda _: messagebox.showinfo("Rules", "Saved"))


# ---------------------------------------------------------------- Stats tab

def preload_charts():
    try:
        import matplotlib.backends.backend_agg  # noqa: F401  (the slow part: fonts and the renderer)
        import matplotlib.figure  # noqa: F401
    except Exception:
        pass  # the Stats page reports the real error when it loads


class StatsTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.canvas = None
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="Strat").pack(side="left")
        self.filter = tk.StringVar(value="All")
        self.filter_box = ttk.Combobox(top, textvariable=self.filter, state="readonly", width=30)
        self.filter_box.pack(side="left", padx=4)
        self.filter_box.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left")
        self.totals = ttk.Label(top)
        self.totals.pack(side="right")
        self.loading = ttk.Label(self, text="Loading charts...", style="Muted.TLabel")
        self.loading.pack(pady=20)
        self.refresh()
        self.after(50, self.build_charts)  # the page shows first; loading the chart library takes a few seconds

    def build_charts(self):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure

        self.figure = Figure(figsize=(8, 6.5), tight_layout=True)
        self.win_axis = self.figure.add_subplot(3, 1, 1)
        self.time_axis = self.figure.add_subplot(3, 1, 2)
        self.coin_axis = self.figure.add_subplot(3, 1, 3)
        self.loading.destroy()
        self.canvas = FigureCanvasTkAgg(self.figure, master=self)
        self.canvas.get_tk_widget().pack(fill="both", expand=True, pady=8)
        self.refresh()

    def refresh(self):
        rows = runner.read_stats()
        self.filter_box.configure(values=["All", *sorted({r["strat"] for r in rows})])
        if self.filter.get() != "All":
            rows = [r for r in rows if r["strat"] == self.filter.get()]
        summary = runner.summarize(rows)
        minutes, seconds = divmod(round(summary["avg_time"]), 60)
        self.totals.configure(text=(f"Games {summary['games']}  Wins {summary['wins']}  Losses {summary['losses']}  "
                                    f"Win rate {summary['win_rate']:.0%}  Avg {minutes}m {seconds}s  "
                                    f"Coins {summary['coins']:,} ({summary['coins_per_hour']:,.0f}/h)  "
                                    f"XP {summary['xp']:,} ({summary['xp_per_hour']:,.0f}/h)"))
        if self.canvas is None:
            return
        names = sorted({r["strat"] for r in rows})
        self.win_axis.clear()
        self.win_axis.bar(names, [runner.summarize([r for r in rows if r["strat"] == n])["win_rate"] * 100 for n in names])
        self.win_axis.set_ylim(0, 100)
        self.win_axis.set_ylabel("Win rate %")
        self.win_axis.set_title("Win rate per strat")
        recent = rows[-50:]
        self.time_axis.clear()
        self.time_axis.plot(range(1, len(recent) + 1), [float(r["seconds"] or 0) / 60 for r in recent], marker="o")
        self.time_axis.set_xlabel("Game (last 50)")
        self.time_axis.set_ylabel("Minutes")
        self.time_axis.set_title("Match time")
        self.coin_axis.clear()
        self.coin_axis.plot(range(1, len(recent) + 1), [int(r.get("coins") or 0) for r in recent], marker="o",
                            label="Coins")
        self.coin_axis.plot(range(1, len(recent) + 1), [int(r.get("xp") or 0) for r in recent], marker="o",
                            label="XP")
        self.coin_axis.set_xlabel("Game (last 50)")
        self.coin_axis.set_title("Earned per match")
        self.coin_axis.legend(loc="upper left")
        self.canvas.draw_idle()


# ---------------------------------------------------------------- app

class App(tk.Tk):
    MAIN = [("Home", "⌂   Home"), ("Strats", "☰   Strats"), ("Setup", "✓   Setup"), ("Settings", "⚙   Settings")]
    ADVANCED = [("Developer", "Developer"), ("Moderation", "Moderation"), ("Stats", "Stats"),
                ("All settings", "All settings")]

    def __init__(self):
        from tds import window

        window.dpi_aware()  # before the Tk window, so drags, screenshots and clicks share one pixel size
        super().__init__()
        self.title("TDS Macro")
        scale = max(1.0, self.winfo_fpixels("1i") / 96)  # keep the window the same size on a scaled display
        self.geometry(f"{round(1000 * scale)}x{round(720 * scale)}")
        self.minsize(round(840 * scale), round(600 * scale))
        self.cfg = config.load()
        config.STRATS.mkdir(exist_ok=True)
        config.TEMPLATES.mkdir(exist_ok=True)
        self.calls = queue.Queue()
        self.discord = None
        self.tesseract = text_reading_ok()
        apply_theme(self, self.cfg["ui"]["theme"])

        self.menu = tk.Frame(self, width=200)
        self.menu.pack(side="left", fill="y")
        self.menu.pack_propagate(False)
        ttk.Separator(self, orient="vertical").pack(side="left", fill="y")
        self.area = ttk.Frame(self)
        self.area.pack(side="left", fill="both", expand=True)
        self.page = tk.StringVar(value="Home")
        self.pages = {}
        self.current = None
        self.home = self.page_for("Home")  # built first: the log goes here
        self.build_menu()
        self.show("Home")
        self.restart_discord()
        self.after(100, self.drain)
        if self.cfg["ui"]["advanced"]:  # warm up the chart library so the Stats page opens fast
            threading.Thread(target=preload_charts, daemon=True, name="preload-charts").start()
        if config.LOAD_WARNING:
            self.after(200, lambda: messagebox.showwarning("Settings reset", config.LOAD_WARNING))

    # ------------------------------------------------ pages

    def wrapped(self, parent, title, subtitle, make):
        frame = ttk.Frame(parent, padding=24)
        header(frame, title, subtitle)
        make(frame).pack(fill="both", expand=True)
        return frame

    def build_page(self, name, parent):
        if name == "Home":
            return HomePage(parent, self)
        if name == "Setup":
            return SetupPage(parent, self)
        if name == "Settings":
            return SettingsPage(parent, self)
        if name == "Strats":
            def tabs(frame):
                notebook = ttk.Notebook(frame)
                notebook.add(RecordTab(notebook, self), text="Record a strat")
                notebook.add(CommunityTab(notebook, self), text="Community strats")
                return notebook
            return self.wrapped(parent, "Strats", "Record your own strats or get them from other players.", tabs)
        makers = {
            "Developer": ("Record what the macro sees, auto-tune it and share logs.", lambda f: DeveloperTab(f, self)),
            "Moderation": ("Review and moderate community uploads.", lambda f: ModerationTab(f, self)),
            "Stats": ("Wins, losses and match times.", lambda f: StatsTab(f)),
            "All settings": ("Every option, for fine-tuning.", lambda f: SettingsTab(f, self)),
        }
        subtitle, make = makers[name]
        return self.wrapped(parent, name, subtitle, make)

    def page_for(self, name):
        if name not in self.pages:
            self.pages[name] = self.build_page(name, self.area)
            restyle(self.pages[name], PALETTE[self.cfg["ui"]["theme"]])
        return self.pages[name]

    def show(self, name):
        page = self.page_for(name)
        if self.current is not None and self.current is not page:
            self.current.pack_forget()
        page.pack(fill="both", expand=True)
        self.current = page
        self.page.set(name)
        self.highlight_menu()
        if name in ("Home", "Setup"):
            page.refresh()

    def build_menu(self):
        colors = PALETTE[self.cfg["ui"]["theme"]]
        self.menu.configure(bg=colors["menu"])
        for child in self.menu.winfo_children():
            child.destroy()
        tk.Label(self.menu, text="TDS Macro", font=(FONT, 14, "bold"), bg=colors["menu"], fg=colors["fg"],
                 anchor="w").pack(fill="x", padx=18, pady=(20, 18))
        items = list(self.MAIN)
        if self.cfg["ui"]["advanced"]:
            items += [None] + list(self.ADVANCED)
        self.menu_items = {}
        for item in items:
            if item is None:
                tk.Label(self.menu, text="ADVANCED", font=(FONT, 8, "bold"), bg=colors["menu"], fg=colors["muted"],
                         anchor="w").pack(fill="x", padx=18, pady=(18, 4))
                continue
            name, label = item
            row = tk.Frame(self.menu, bg=colors["menu"], cursor="hand2")
            row.pack(fill="x", padx=8, pady=1)
            bar = tk.Frame(row, width=3, bg=colors["menu"])
            bar.pack(side="left", fill="y", pady=6)
            text = tk.Label(row, text=label, font=(FONT, 11), bg=colors["menu"], fg=colors["fg"], anchor="w",
                            padx=12, pady=8, cursor="hand2")
            text.pack(side="left", fill="x", expand=True)
            for widget in (row, text, bar):
                widget.bind("<Button-1>", lambda _, n=name: self.show(n))
            self.menu_items[name] = (row, bar, text)
        if not self.cfg["ui"]["advanced"] and self.page.get() in dict(self.ADVANCED):
            self.show("Home")
        self.highlight_menu()

    def highlight_menu(self):
        colors = PALETTE[self.cfg["ui"]["theme"]]
        for name, (row, bar, text) in getattr(self, "menu_items", {}).items():
            on = name == self.page.get()
            bg = colors["menu_on"] if on else colors["menu"]
            row.configure(bg=bg)
            text.configure(bg=bg, font=(FONT, 11, "bold" if on else "normal"))
            bar.configure(bg=colors["accent"] if on else bg)

    def set_theme(self, theme):
        self.cfg["ui"]["theme"] = theme
        config.save(self.cfg)
        apply_theme(self, theme)
        self.build_menu()

    def refresh_pages(self):
        for name in ("Home", "Setup"):
            if name in self.pages:
                self.pages[name].refresh()

    def open_all(self):
        """Build and show every page once (exe self-test)."""
        for name, _ in self.MAIN + self.ADVANCED:
            self.show(name)
            self.update()
        self.show("Home")

    # ------------------------------------------------ threads

    def call(self, fn):
        """Run fn on the tkinter thread. Safe from any thread."""
        self.calls.put(fn)

    def call_wait(self, fn, timeout=10):
        """Run fn on the tkinter thread and wait for its result (None on timeout or error)."""
        box, done, cancelled = [None], threading.Event(), threading.Event()

        def run():
            if cancelled.is_set():
                return  # the phone was already told the app is busy
            try:
                box[0] = fn()
            except Exception as err:
                self.home.append(f"Phone command failed: {err!r}")
            finally:
                done.set()

        self.calls.put(run)
        if not done.wait(timeout):
            cancelled.set()
        return box[0]

    def runner_event(self, kind, data):
        """Runner listener that forwards to the current Discord bot, even after a restart."""
        if self.discord:
            self.discord.on_event(kind, data)

    def restart_discord(self):
        """(Re)start phone control from the current settings."""
        resume_after = None
        if self.discord:
            self.discord.stop()
            resume_after = self.discord.after
            self.discord = None
        settings = self.cfg["discord"]
        if settings["enabled"] and settings["token"] and settings["channel_id"] and settings["user_id"]:
            from tds import discordbot

            try:
                bot = discordbot.DiscordBot(GuiBridge(self), self.cfg, log=self.log)
                bot.after = resume_after  # None means "start from the newest message"
                self.discord = bot.start()
            except ValueError as err:
                self.log(f"Discord: {err}")

    def log(self, line):
        self.call(lambda: self.home.append(line))

    def ask(self, prompt):
        """Ask the user from a worker thread and wait for the answer."""
        answer, done = [None], threading.Event()

        def show():
            answer[0] = simpledialog.askstring("TDS Macro", prompt, parent=self)
            done.set()

        self.call(show)
        done.wait()
        return answer[0]

    def drain(self):
        while not self.calls.empty():
            self.calls.get()()
        self.after(100, self.drain)


if __name__ == "__main__":
    App().mainloop()
