"""TDS Macro GUI.

Tabs: Strategies, Record, Settings, Discord, Extras, Stats.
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

from tds import community, config, devlog, moderation, recovery, runner, scanner, strat as S, tuner, vision
from tds.context import Context
from tds.recorder import Recorder

MODES = ["Easy", "Casual", "Intermediate", "Molten", "Fallen", "Hardcore", "Voidcore"]
TEMPLATES = [
    ("play.png", "Main lobby Play button"),
    ("ready.png", "Ready button in the in-game lobby"),
    ("e_prompt.png", "The E interaction prompt"),
    ("map_search.png", "Search box in the map menu"),
    ("veto.png", "Veto button (map already in rotation)"),
    ("victory.png", "Victory screen text"),
    ("defeat.png", "Defeat screen text"),
    ("restart.png", "Restart button on the end screen"),
    ("play_again.png", "Play Again button on the end screen"),
    ("revive.png", "Revive ticket prompt"),
    ("cancel.png", "Cancel button on the revive prompt"),
    ("disconnected.png", "Roblox disconnect dialog"),
    ("skip.png", "Skip wave button"),
    ("tower_menu.png", "Any part of the open tower panel"),
    ("upgrade_ready.png", "Upgrade button when affordable"),
    ("max_level.png", "Tower panel when fully upgraded"),
    ("sell.png", "Sell button"),
    ("target_button.png", "Targeting button in the tower panel"),
    ("cannot_place.png", "'Cannot place here' message"),
    ("get_more.png", "'Not enough money' prompt"),
    ("hologram_cooldown.png", "Hologram cooldown message"),
    ("ability_cooldown.png", "Ability cooldown message"),
    ("modifiers.png", "Modifiers button (optional)"),
    ("modifier_search.png", "Modifier search box (optional)"),
    ("modifiers_done.png", "Modifier confirm button (optional)"),
    ("inventory.png", "Inventory button (auto equip)"),
    ("inventory_search.png", "Inventory search box (auto equip)"),
    ("equip.png", "Equip button (auto equip)"),
    ("close.png", "Close button for menus"),
    ("party.png", "Party button (party host)"),
    ("party_name_box.png", "Party player name box"),
    ("party_invite.png", "Party invite button"),
    ("accept_invite.png", "Accept invite button (party member)"),
    ("rewards.png", "Playtime rewards button"),
    ("claim.png", "Claim button in rewards"),
    ("close_rewards.png", "Close button in rewards"),
]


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


# ---------------------------------------------------------------- screen picking

def drag_box(root, done):
    """Hide the app, let the user drag a box on screen, call done((x, y, w, h)) in screen pixels."""
    root.withdraw()
    overlay = tk.Toplevel(root)
    overlay.attributes("-fullscreen", True)
    overlay.attributes("-alpha", 0.3)
    overlay.attributes("-topmost", True)
    canvas = tk.Canvas(overlay, cursor="cross", bg="black", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    state = {}

    def press(event):
        state["start"] = (event.x_root, event.y_root)
        state["rect"] = canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="red", width=2)

    def drag(event):
        if "rect" in state:
            x0, y0 = state["start"]
            canvas.coords(state["rect"], x0 - overlay.winfo_rootx(), y0 - overlay.winfo_rooty(), event.x, event.y)

    def release(event):
        x0, y0 = state.get("start", (event.x_root, event.y_root))
        box = (min(x0, event.x_root), min(y0, event.y_root), abs(event.x_root - x0), abs(event.y_root - y0))
        overlay.destroy()

        def finish():
            root.deiconify()
            if box[2] > 3 and box[3] > 3:
                done(box)

        root.after(250, finish)  # let the overlay disappear before the screenshot

    def cancel(_):
        overlay.destroy()
        root.deiconify()

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<B1-Motion>", drag)
    canvas.bind("<ButtonRelease-1>", release)
    overlay.bind("<Escape>", cancel)


def capture_template(root, name, done):
    def save(box):
        import pyautogui

        path = config.TEMPLATES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        pyautogui.screenshot(region=box).save(path)
        vision.clear_template_cache()
        done(path)

    drag_box(root, save)


def box_to_fraction(box):
    from tds import window

    left, top, width, height = window.client_rect()
    x, y, w, h = box
    return [round((x - left) / width, 4), round((y - top) / height, 4), round(w / width, 4), round(h / height, 4)]


# ---------------------------------------------------------------- Strategies tab

class StrategiesTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.paths = [tk.StringVar(), tk.StringVar()]
        self.ctx = None
        self.runner = None
        self.worker = None
        self.hotkeys = None

        for index, label in enumerate(("Strat 1", "Strat 2 (rotation)")):
            row = ttk.Frame(self)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=18).pack(side="left")
            ttk.Entry(row, textvariable=self.paths[index]).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="Browse", command=lambda i=index: self.browse(i)).pack(side="left", padx=2)
            ttk.Button(row, text="Clear", command=lambda i=index: self.clear(i)).pack(side="left")

        self.info = tk.Text(self, height=7, state="disabled", wrap="word")
        self.info.pack(fill="x", pady=6)

        controls = ttk.Frame(self)
        controls.pack(fill="x")
        self.rotation = tk.BooleanVar(value=app.cfg["options"]["rotation"])
        ttk.Checkbutton(controls, text="Rotate strats", variable=self.rotation).pack(side="left")
        self.dry_run = tk.BooleanVar(value=app.cfg["options"]["dry_run"])
        ttk.Checkbutton(controls, text="Dry run", variable=self.dry_run).pack(side="left", padx=8)
        ttk.Label(controls, text="Matches (0 = forever)").pack(side="left")
        self.matches = tk.IntVar(value=0)
        ttk.Spinbox(controls, from_=0, to=99999, width=6, textvariable=self.matches).pack(side="left", padx=4)
        ttk.Button(controls, text="Start", command=self.start).pack(side="left", padx=2)
        ttk.Button(controls, text="Pause", command=self.pause).pack(side="left", padx=2)
        ttk.Button(controls, text="Stop", command=self.stop).pack(side="left", padx=2)
        self.score = ttk.Label(controls, text="")
        self.score.pack(side="right")

        self.log_box = ScrolledText(self, height=16, state="disabled")
        self.log_box.pack(fill="both", expand=True, pady=6)
        self.show_info()
        self.after(300, self.tick)

    def browse(self, index):
        path = filedialog.askopenfilename(initialdir=config.STRATS, filetypes=[("Strat", "*.strat"), ("All", "*.*")])
        if path:
            self.paths[index].set(path)
            self.show_info()

    def clear(self, index):
        self.paths[index].set("")
        self.show_info()

    def load(self):
        return [S.load(var.get().strip()) for var in self.paths if var.get().strip()]

    def show_info(self):
        try:
            strats = self.load()
        except (OSError, S.StratError) as err:
            text = f"Error: {err}"
        else:
            parts = []
            for strat in strats:
                warnings = S.unknown_tower_refs(strat)
                parts.append(
                    f"{strat.title} by {strat.info.get('author', '?')}\n"
                    f"  Map: {strat.map}   Mode: {strat.difficulty}   Steps: {len(strat.steps)}\n"
                    f"  Towers: {', '.join(strat.required_towers) or '-'}   Income: {strat.info.get('income', '-')}"
                    + (f"\n  Warning: {warnings[0]}" if warnings else "")
                )
            text = "\n".join(parts) or "Pick a .strat file."
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("end", text)
        self.info.configure(state="disabled")

    def running(self):
        return self.worker is not None and self.worker.is_alive()

    def start(self):
        if self.running():
            return
        try:
            strats = self.load()
            if not strats:
                raise S.StratError("Pick at least one strat")
            recovery.launch_link(self.app.cfg["roblox"]["vip_link"])
        except (OSError, S.StratError, ValueError) as err:
            messagebox.showerror("Cannot start", str(err))
            return
        for var in self.paths:
            if var.get().strip() and not scan_ok(var.get().strip()):
                return
        dry = self.dry_run.get()
        dev = devlog.DevLog(self.app.cfg, capture=not dry)
        self.ctx = Context(self.app.cfg, log=self.app.log, dry_run=dry, dev=dev)
        self.runner = runner.Runner(self.ctx, strats, self.rotation.get(), self.matches.get())
        try:
            self.hotkeys = runner.start_hotkeys(self.ctx)
        except Exception as err:
            self.app.log(f"Hotkeys unavailable: {err}")
        self.worker = threading.Thread(target=self.run_worker, daemon=True)
        self.worker.start()

    def run_worker(self):
        try:
            self.runner.run()
        except Exception as err:
            self.app.log(f"Crashed: {err!r}")
        finally:
            if self.hotkeys:
                self.hotkeys.stop()

    def pause(self):
        if not self.ctx:
            return
        if self.ctx.pause_event.is_set():
            self.ctx.pause_event.clear()
            self.app.log("Resumed")
        else:
            self.ctx.pause_event.set()
            self.app.log("Paused")

    def stop(self):
        if self.ctx:
            self.ctx.stop_event.set()

    def append(self, line):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def tick(self):
        if self.runner:
            r = self.runner
            self.score.configure(text=f"Matches {r.matches}  Wins {r.wins}  Losses {r.losses}  [{self.ctx.phase_name}]")
        self.after(300, self.tick)


# ---------------------------------------------------------------- Record tab

class RecordTab(ttk.Frame):
    FLAGS = ["autoSkip", "autoChain", "autoCaravan", "autoDropTheBeat", "abilitySpam", "moveEnabled"]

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
        flags.pack(fill="x", pady=6)
        self.flags = {}
        for name in self.FLAGS:
            var = tk.BooleanVar(value=name == "autoSkip")
            ttk.Checkbutton(flags, text=name, variable=var).pack(side="left", padx=4)
            self.flags[name] = var

        buttons = ttk.Frame(self)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Start recording", command=self.start).pack(side="left")
        ttk.Button(buttons, text="Stop and save", command=self.finish).pack(side="left", padx=4)
        keys = app.cfg["record_keys"]
        ttk.Label(self, text="Hotkeys: " + "   ".join(f"{k} {v}" for k, v in keys.items())).pack(anchor="w", pady=4)

        self.steps = tk.Listbox(self, height=14)
        self.steps.pack(fill="both", expand=True, pady=6)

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
        def done(box):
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


# ---------------------------------------------------------------- Discord tab

class DiscordTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        ttk.Label(self, text="Webhook URL").pack(anchor="w")
        self.url = tk.StringVar(value=app.cfg["webhook"]["url"])
        ttk.Entry(self, textvariable=self.url, width=80, show="*").pack(fill="x")
        self.screenshot = tk.BooleanVar(value=app.cfg["webhook"]["screenshot"])
        ttk.Checkbutton(self, text="Attach a screenshot after each match", variable=self.screenshot).pack(anchor="w", pady=4)
        row = ttk.Frame(self)
        row.pack(anchor="w", pady=6)
        ttk.Button(row, text="Save", command=self.save).pack(side="left")
        ttk.Button(row, text="Send test", command=self.test).pack(side="left", padx=4)
        ttk.Label(self, text="Keep the webhook URL private. Anyone with it can post to your channel.").pack(anchor="w")

    def save(self):
        self.app.cfg["webhook"] = {"url": self.url.get().strip(), "screenshot": self.screenshot.get()}
        config.save(self.app.cfg)
        messagebox.showinfo("Discord", "Saved")

    def test(self):
        cfg = json.loads(json.dumps(self.app.cfg))
        cfg["webhook"]["url"] = self.url.get().strip()
        if not cfg["webhook"]["url"]:
            messagebox.showwarning("Discord", "Enter a webhook URL first.")
            return
        error = runner.send_webhook(cfg, "TDS Macro test message")
        if error:
            messagebox.showerror("Discord", error)
        else:
            messagebox.showinfo("Discord", "Sent")


# ---------------------------------------------------------------- Extras tab

class ExtrasTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        options, party = app.cfg["options"], app.cfg["party"]
        self.flags = {}
        for name, label in (("use_restart", "Click Restart after a match (same strat)"),
                            ("use_play_again", "Click Play Again after a match"),
                            ("check_map", "Check the map name when a match loads"),
                            ("auto_equip", "Auto equip required towers (verify your hotbar)"),
                            ("collect_rewards", "Claim playtime rewards in the main lobby")):
            var = tk.BooleanVar(value=options[name])
            ttk.Checkbutton(self, text=label, variable=var).pack(anchor="w")
            self.flags[name] = var

        ttk.Label(self, text="VIP server link (empty = public server)", font=("", 10, "bold")).pack(anchor="w", pady=(12, 0))
        self.vip = tk.StringVar(value=app.cfg["roblox"]["vip_link"])
        ttk.Entry(self, textvariable=self.vip, width=80).pack(fill="x")

        ttk.Label(self, text="Party", font=("", 10, "bold")).pack(anchor="w", pady=(12, 0))
        self.party = tk.BooleanVar(value=party["enabled"])
        ttk.Checkbutton(self, text="Play in a party", variable=self.party).pack(anchor="w")
        row = ttk.Frame(self)
        row.pack(anchor="w")
        ttk.Label(row, text="Role").pack(side="left")
        self.role = tk.StringVar(value=party["role"])
        ttk.Combobox(row, textvariable=self.role, values=["Host", "Member"], state="readonly", width=10).pack(side="left", padx=4)
        ttk.Label(row, text="Members (host only, comma separated)").pack(side="left", padx=(12, 4))
        self.members = tk.StringVar(value=party["members"])
        ttk.Entry(row, textvariable=self.members, width=40).pack(side="left")

        ttk.Button(self, text="Save", command=self.save).pack(anchor="w", pady=12)

    def save(self):
        try:
            recovery.launch_link(self.vip.get())
        except ValueError as err:
            messagebox.showerror("VIP link", str(err))
            return
        for name, var in self.flags.items():
            self.app.cfg["options"][name] = var.get()
        self.app.cfg["roblox"]["vip_link"] = self.vip.get().strip()
        self.app.cfg["party"] = {"enabled": self.party.get(), "role": self.role.get(), "members": self.members.get()}
        config.save(self.app.cfg)
        messagebox.showinfo("Extras", "Saved")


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
        api = self.api()

        def done(result):
            if result[0] == "browser":
                webbrowser.open(result[1])
            else:
                self.refresh()
        self.background(lambda: action(api, upload), done)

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

class StatsTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure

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

        self.figure = Figure(figsize=(8, 5), tight_layout=True)
        self.win_axis = self.figure.add_subplot(2, 1, 1)
        self.time_axis = self.figure.add_subplot(2, 1, 2)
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
                                    f"Win rate {summary['win_rate']:.0%}  Avg {minutes}m {seconds}s"))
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
        self.canvas.draw_idle()


# ---------------------------------------------------------------- app

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("TDS Macro")
        self.geometry("900x680")
        self.cfg = config.load()
        config.STRATS.mkdir(exist_ok=True)
        config.TEMPLATES.mkdir(exist_ok=True)
        self.calls = queue.Queue()

        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        self.strategies = StrategiesTab(tabs, self)
        tabs.add(self.strategies, text="Strategies")
        tabs.add(RecordTab(tabs, self), text="Record")
        tabs.add(SettingsTab(tabs, self), text="Settings")
        tabs.add(DiscordTab(tabs, self), text="Discord")
        tabs.add(ExtrasTab(tabs, self), text="Extras")
        tabs.add(DeveloperTab(tabs, self), text="Developer")
        tabs.add(CommunityTab(tabs, self), text="Community")
        tabs.add(ModerationTab(tabs, self), text="Moderation")
        stats = StatsTab(tabs)
        tabs.add(stats, text="Stats")
        tabs.bind("<<NotebookTabChanged>>", lambda _: stats.refresh())
        self.after(100, self.drain)
        if config.LOAD_WARNING:
            self.after(200, lambda: messagebox.showwarning("Settings reset", config.LOAD_WARNING))

    def call(self, fn):
        """Run fn on the tkinter thread. Safe from any thread."""
        self.calls.put(fn)

    def log(self, line):
        self.call(lambda: self.strategies.append(line))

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
