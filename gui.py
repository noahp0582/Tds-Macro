"""TDS Macro GUI: Run, Strat Editor, Settings and Stats tabs."""

import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

import macro

STRATS_DIR = macro.ROOT / "strats"
ACTION_FIELDS = {
    "place": ["slot", "pos", "cost"],
    "upgrade": ["pos", "cost"],
    "sell": ["pos"],
    "skip": [],
    "target": ["pos", "mode"],
    "ability": ["pos", "repeat_every"],
}


def pick_points(root, count, done):
    """Hide the window, wait for `count` left clicks, call done(list of [x, y] fractions)."""
    from pynput import mouse
    import pyautogui

    width, height = pyautogui.size()
    points = []
    root.withdraw()

    def on_click(x, y, button, pressed):
        if pressed and button == mouse.Button.left:
            points.append([round(x / width, 4), round(y / height, 4)])
            if len(points) == count:
                root.after(0, finish)
                return False

    def finish():
        root.deiconify()
        done(points)

    mouse.Listener(on_click=on_click).start()


# ---------------------------------------------------------------- Run tab

class RunTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.messages = queue.Queue()
        self.macro = None

        queue_box = ttk.LabelFrame(self, text="Strat queue (runs in order, wraps around)")
        queue_box.pack(fill="x")
        self.queue_list = tk.Listbox(queue_box, height=5)
        self.queue_list.pack(side="left", fill="x", expand=True, padx=4, pady=4)
        buttons = ttk.Frame(queue_box)
        buttons.pack(side="left", padx=4)
        ttk.Button(buttons, text="Add", command=self.add_strats).pack(fill="x")
        ttk.Button(buttons, text="Remove", command=self.remove_strat).pack(fill="x")

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=8)
        ttk.Label(controls, text="Loops").pack(side="left")
        self.loops = tk.IntVar(value=10)
        ttk.Spinbox(controls, from_=1, to=9999, width=6, textvariable=self.loops).pack(side="left", padx=4)
        self.dry_run = tk.BooleanVar()
        ttk.Checkbutton(controls, text="Dry run (no input)", variable=self.dry_run).pack(side="left", padx=8)
        self.keep_going = tk.BooleanVar()
        ttk.Checkbutton(controls, text="Keep going (restart + vote)", variable=self.keep_going).pack(side="left")
        ttk.Button(controls, text="Start", command=self.start).pack(side="left", padx=2)
        ttk.Button(controls, text="Stop", command=self.stop).pack(side="left", padx=2)
        ttk.Button(controls, text="Record strat", command=self.record).pack(side="left", padx=2)
        self.score = ttk.Label(controls, text="Wins 0  Losses 0")
        self.score.pack(side="right")

        self.log_box = ScrolledText(self, height=18, state="disabled")
        self.log_box.pack(fill="both", expand=True)
        self.after(100, self.drain_log)

    def add_strats(self):
        for path in filedialog.askopenfilenames(initialdir=STRATS_DIR, filetypes=[("Strat", "*.json")]):
            self.queue_list.insert("end", path)

    def remove_strat(self):
        for index in reversed(self.queue_list.curselection()):
            self.queue_list.delete(index)

    def log(self, text):
        self.messages.put(text)  # worker threads never touch tkinter directly

    def drain_log(self):
        while not self.messages.empty():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", self.messages.get() + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        if self.macro:
            self.score.configure(text=f"Wins {self.macro.wins}  Losses {self.macro.losses}")
        self.after(100, self.drain_log)

    def busy(self):
        if self.macro and self.macro.worker.is_alive():
            messagebox.showinfo("TDS Macro", "The macro is already running.")
            return True
        return False

    def start(self):
        if self.busy():
            return
        paths = self.queue_list.get(0, "end")
        if not paths:
            messagebox.showwarning("TDS Macro", "Add at least one strat to the queue.")
            return
        try:
            strats = [macro.load_strat(p) for p in paths]
        except macro.StratError as err:
            messagebox.showerror("Bad strat", str(err))
            return
        self.macro = macro.Macro(self.app.cfg, log=self.log, dry_run=self.dry_run.get())
        self.macro.worker = threading.Thread(
            target=self.macro.run, args=(strats, self.loops.get(), self.keep_going.get()), daemon=True
        )
        self.macro.worker.start()

    def stop(self):
        if self.macro:
            self.macro.stop.set()

    def record(self):
        if self.busy():
            return
        name = simpledialog.askstring("Record", "Strat name:", parent=self)
        map_name = name and simpledialog.askstring("Record", "Map name (must match templates/maps/<map>.png):", parent=self)
        mode = map_name and simpledialog.askstring("Record", "Mode (must match templates/modes/<mode>.png):", parent=self)
        path = mode and filedialog.asksaveasfilename(
            initialdir=STRATS_DIR, defaultextension=".json", filetypes=[("Strat", "*.json")]
        )
        if not path:
            return
        self.macro = macro.Macro(self.app.cfg, log=self.log)
        self.macro.worker = threading.Thread(
            target=self.safe_record, args=(path, name, map_name, mode), daemon=True
        )
        self.macro.worker.start()

    def safe_record(self, *args):
        try:
            self.macro.record(*args)
        except macro.StratError as err:
            self.log(f"Not saved: {err}")


# ---------------------------------------------------------------- Strat Editor tab

class StepDialog(tk.Toplevel):
    """Add or edit one step. Shows only the fields the action uses."""

    def __init__(self, parent, step=None):
        super().__init__(parent)
        self.title("Step")
        self.result = None
        step = step or {"wave": 1, "action": "place", "slot": 1, "pos": [0.5, 0.5]}
        pos = step.get("pos", [0.5, 0.5])

        self.vars = {
            "action": tk.StringVar(value=step["action"]),
            "wave": tk.StringVar(value=step["wave"]),
            "slot": tk.StringVar(value=step.get("slot", 1)),
            "x": tk.StringVar(value=pos[0]),
            "y": tk.StringVar(value=pos[1]),
            "cost": tk.StringVar(value=step.get("cost", 0)),
            "mode": tk.StringVar(value=step.get("mode", "first")),
            "repeat_every": tk.StringVar(value=step.get("repeat_every", 0)),
        }

        form = ttk.Frame(self, padding=8)
        form.pack(fill="both")
        self.rows = {}

        def row(key, label, widget):
            frame = ttk.Frame(form)
            ttk.Label(frame, text=label, width=16).pack(side="left")
            widget(frame).pack(side="left", fill="x", expand=True)
            frame.pack(fill="x", pady=2)
            self.rows[key] = frame

        row("action", "Action", lambda f: ttk.Combobox(
            f, textvariable=self.vars["action"], values=list(ACTION_FIELDS), state="readonly"))
        row("wave", "Wave", lambda f: ttk.Entry(f, textvariable=self.vars["wave"]))
        row("slot", "Hotbar slot (1-5)", lambda f: ttk.Spinbox(f, from_=1, to=5, textvariable=self.vars["slot"]))
        row("pos", "Position x, y", self.pos_widget)
        row("cost", "Wait for money", lambda f: ttk.Entry(f, textvariable=self.vars["cost"]))
        row("mode", "Target mode", lambda f: ttk.Combobox(
            f, textvariable=self.vars["mode"], values=macro.TARGET_MODES, state="readonly"))
        row("repeat_every", "Repeat every (s, 0 = once)", lambda f: ttk.Entry(f, textvariable=self.vars["repeat_every"]))

        buttons = ttk.Frame(self, padding=8)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="OK", command=self.ok).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)

        self.vars["action"].trace_add("write", lambda *_: self.show_fields())
        self.show_fields()
        self.transient(parent)
        self.grab_set()
        self.wait_window()

    def pos_widget(self, frame):
        box = ttk.Frame(frame)
        ttk.Entry(box, textvariable=self.vars["x"], width=8).pack(side="left")
        ttk.Entry(box, textvariable=self.vars["y"], width=8).pack(side="left", padx=4)
        ttk.Button(box, text="Pick on screen", command=self.pick).pack(side="left")
        return box

    def pick(self):
        def done(points):
            self.vars["x"].set(points[0][0])
            self.vars["y"].set(points[0][1])
        pick_points(self.master.winfo_toplevel(), 1, done)  # hiding the main window also hides this dialog

    def show_fields(self):
        used = ACTION_FIELDS[self.vars["action"].get()]
        for key in ("slot", "pos", "cost", "mode", "repeat_every"):
            if key in used:
                self.rows[key].pack(fill="x", pady=2)
            else:
                self.rows[key].pack_forget()

    def ok(self):
        action = self.vars["action"].get()
        used = ACTION_FIELDS[action]
        try:
            step = {"wave": int(self.vars["wave"].get()), "action": action}
            if "slot" in used:
                step["slot"] = int(self.vars["slot"].get())
            if "pos" in used:
                step["pos"] = [float(self.vars["x"].get()), float(self.vars["y"].get())]
            if "cost" in used and float(self.vars["cost"].get()):
                step["cost"] = int(float(self.vars["cost"].get()))
            if "mode" in used:
                step["mode"] = self.vars["mode"].get()
            if "repeat_every" in used and float(self.vars["repeat_every"].get()):
                step["repeat_every"] = float(self.vars["repeat_every"].get())
            macro.validate_strat({"name": "x", "map": "x", "mode": "x", "steps": [step]})
        except ValueError as err:  # StratError is a ValueError too
            messagebox.showerror("Bad step", str(err), parent=self)
            return
        self.result = step
        self.destroy()


class EditorTab(ttk.Frame):
    COLUMNS = ("wave", "action", "slot", "pos", "cost", "extra")

    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.path = None
        self.steps = []

        header = ttk.Frame(self)
        header.pack(fill="x")
        self.name, self.map, self.mode = tk.StringVar(), tk.StringVar(), tk.StringVar()
        for label, var in (("Name", self.name), ("Map", self.map), ("Mode", self.mode)):
            ttk.Label(header, text=label).pack(side="left")
            ttk.Entry(header, textvariable=var, width=18).pack(side="left", padx=(2, 10))

        self.table = ttk.Treeview(self, columns=self.COLUMNS, show="headings", height=16)
        for column in self.COLUMNS:
            self.table.heading(column, text=column.title())
            self.table.column(column, width=90, anchor="center")
        self.table.pack(fill="both", expand=True, pady=8)
        self.table.bind("<Double-1>", lambda _: self.edit())

        buttons = ttk.Frame(self)
        buttons.pack(fill="x")
        for text, command in (
            ("New", self.new), ("Open", self.open), ("Save", self.save),
            ("Add step", self.add), ("Edit", self.edit), ("Delete", self.delete),
            ("Move up", lambda: self.move(-1)), ("Move down", lambda: self.move(1)),
        ):
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=2)

    def refresh(self, select=None):
        self.table.delete(*self.table.get_children())
        for index, step in enumerate(self.steps):
            extra = step.get("mode") or (f"every {step['repeat_every']}s" if step.get("repeat_every") else "")
            pos = step.get("pos")
            self.table.insert("", "end", iid=str(index), values=(
                step["wave"], step["action"], step.get("slot", ""),
                f"{pos[0]:.3f}, {pos[1]:.3f}" if pos else "", step.get("cost", ""), extra,
            ))
        if select is not None and 0 <= select < len(self.steps):
            self.table.selection_set(str(select))

    def selected(self):
        selection = self.table.selection()
        return int(selection[0]) if selection else None

    def new(self):
        self.path, self.steps = None, []
        for var in (self.name, self.map, self.mode):
            var.set("")
        self.refresh()

    def open(self):
        path = filedialog.askopenfilename(initialdir=STRATS_DIR, filetypes=[("Strat", "*.json")])
        if not path:
            return
        try:
            strat = macro.load_strat(path)
        except macro.StratError as err:
            messagebox.showerror("Bad strat", str(err))
            return
        self.path = path
        self.name.set(strat["name"])
        self.map.set(strat["map"])
        self.mode.set(strat["mode"])
        self.steps = strat["steps"]
        self.refresh()

    def save(self):
        strat = {"name": self.name.get().strip(), "map": self.map.get().strip(),
                 "mode": self.mode.get().strip(), "steps": self.steps}
        path = self.path or filedialog.asksaveasfilename(
            initialdir=STRATS_DIR, defaultextension=".json", filetypes=[("Strat", "*.json")])
        if not path:
            return
        try:
            macro.save_strat(strat, path)
        except macro.StratError as err:
            messagebox.showerror("Not saved", str(err))
            return
        self.path = path
        messagebox.showinfo("Saved", f"Saved {Path(path).name}")

    def add(self):
        index = self.selected()
        template = dict(self.steps[index]) if index is not None else None
        step = StepDialog(self, template).result
        if step:
            at = len(self.steps) if index is None else index + 1
            self.steps.insert(at, step)
            self.refresh(at)

    def edit(self):
        index = self.selected()
        if index is None:
            return
        step = StepDialog(self, self.steps[index]).result
        if step:
            self.steps[index] = step
            self.refresh(index)

    def delete(self):
        index = self.selected()
        if index is not None:
            del self.steps[index]
            self.refresh(min(index, len(self.steps) - 1))

    def move(self, offset):
        index = self.selected()
        target = None if index is None else index + offset
        if target is not None and 0 <= target < len(self.steps):
            self.steps[index], self.steps[target] = self.steps[target], self.steps[index]
            self.refresh(target)


# ---------------------------------------------------------------- Settings tab

class SettingsTab(ttk.Frame):
    REGIONS = ("wave_region", "money_region", "target_text_region", "map_name_region")
    POSITIONS = ("skip_pos", "target_button_pos", "ability_button_pos")
    NUMBERS = ("action_delay", "poll_interval", "match_confidence", "requeue_timeout")

    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.vars = {}

        def row(key, label, value, pick_count=0):
            frame = ttk.Frame(self)
            ttk.Label(frame, text=label, width=22).pack(side="left")
            var = tk.StringVar(value=value)
            ttk.Entry(frame, textvariable=var, width=40).pack(side="left")
            if pick_count:
                ttk.Button(frame, text="Pick", command=lambda: self.pick(key, pick_count)).pack(side="left", padx=4)
            frame.pack(fill="x", pady=1)
            self.vars[key] = var

        cfg = app.cfg
        ttk.Label(self, text="Keys", font=("", 10, "bold")).pack(anchor="w")
        for name, value in cfg["keys"].items():
            row(f"keys.{name}", name, value)
        ttk.Label(self, text="Screen regions: click top-left, then bottom-right", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        for name in self.REGIONS:
            row(name, name, json.dumps(cfg[name]), pick_count=2)
        ttk.Label(self, text="Buttons: click the button", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        for name in self.POSITIONS:
            row(name, name, json.dumps(cfg[name]), pick_count=1)
        ttk.Label(self, text="Timing", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        for name in self.NUMBERS:
            row(name, name, cfg[name])
        ttk.Label(self, text="Discord", font=("", 10, "bold")).pack(anchor="w", pady=(8, 0))
        row("webhook_url", "Webhook URL", cfg["webhook_url"])
        self.screenshot = tk.BooleanVar(value=cfg["webhook_screenshot"])
        ttk.Checkbutton(self, text="Attach screenshot", variable=self.screenshot).pack(anchor="w")

        buttons = ttk.Frame(self)
        buttons.pack(fill="x", pady=8)
        ttk.Button(buttons, text="Save", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Test webhook", command=self.test_webhook).pack(side="left", padx=4)

    def pick(self, key, count):
        def done(points):
            value = points[0] + points[1] if count == 2 else points[0]
            self.vars[key].set(json.dumps(value))
        pick_points(self.winfo_toplevel(), count, done)

    def build(self):
        """Form values -> config dict. Raises ValueError on bad input."""
        cfg = json.loads(json.dumps(self.app.cfg))
        for key, var in self.vars.items():
            text = var.get().strip()
            if key.startswith("keys."):
                cfg["keys"][key[5:]] = text.lower()
            elif key in self.REGIONS or key in self.POSITIONS:
                value = json.loads(text)
                size = 4 if key in self.REGIONS else 2
                if len(value) != size or not all(0 <= v <= 1 for v in value):
                    raise ValueError(f"{key} needs {size} numbers from 0 to 1")
                cfg[key] = value
            elif key in self.NUMBERS:
                cfg[key] = float(text)
            else:
                cfg[key] = text
        cfg["webhook_screenshot"] = self.screenshot.get()
        return cfg

    def save(self):
        try:
            cfg = self.build()
        except (ValueError, TypeError) as err:
            messagebox.showerror("Bad setting", str(err))
            return
        macro.save_config(cfg)
        self.app.cfg.clear()
        self.app.cfg.update(cfg)
        messagebox.showinfo("Saved", "Settings saved")

    def test_webhook(self):
        try:
            cfg = self.build()
        except (ValueError, TypeError) as err:
            messagebox.showerror("Bad setting", str(err))
            return
        if not cfg["webhook_url"]:
            messagebox.showwarning("Webhook", "Enter a webhook URL first.")
            return
        error = macro.send_webhook(cfg, "TDS Macro test message")
        if error:
            messagebox.showerror("Webhook", error)
        else:
            messagebox.showinfo("Webhook", "Sent")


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
        self.filter_box = ttk.Combobox(top, textvariable=self.filter, state="readonly", width=24)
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
        rows = macro.read_stats()
        strats = sorted({r["strat"] for r in rows})
        self.filter_box.configure(values=["All", *strats])
        if self.filter.get() != "All":
            rows = [r for r in rows if r["strat"] == self.filter.get()]

        summary = macro.summarize(rows)
        minutes, seconds = divmod(round(summary["avg_time"]), 60)
        self.totals.configure(text=(
            f"Games {summary['games']}  Wins {summary['wins']}  Losses {summary['losses']}  "
            f"Win rate {summary['win_rate']:.0%}  Avg {minutes}m {seconds}s"
        ))

        self.win_axis.clear()
        names = sorted({r["strat"] for r in rows})
        rates = [macro.summarize([r for r in rows if r["strat"] == n])["win_rate"] * 100 for n in names]
        self.win_axis.bar(names, rates)
        self.win_axis.set_ylim(0, 100)
        self.win_axis.set_ylabel("Win rate %")
        self.win_axis.set_title("Win rate per strat")

        self.time_axis.clear()
        recent = rows[-50:]
        self.time_axis.plot(
            range(1, len(recent) + 1),
            [float(r["seconds"]) / 60 for r in recent],
            marker="o",
        )
        self.time_axis.set_xlabel("Game (last 50)")
        self.time_axis.set_ylabel("Minutes")
        self.time_axis.set_title("Match time")
        self.canvas.draw_idle()


# ---------------------------------------------------------------- app

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("TDS Macro")
        self.geometry("820x620")
        self.cfg = macro.load_config()
        STRATS_DIR.mkdir(exist_ok=True)

        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        tabs.add(RunTab(tabs, self), text="Run")
        tabs.add(EditorTab(tabs), text="Strat Editor")
        tabs.add(SettingsTab(tabs, self), text="Settings")
        stats = StatsTab(tabs)
        tabs.add(stats, text="Stats")
        tabs.bind("<<NotebookTabChanged>>", lambda _: stats.refresh())


if __name__ == "__main__":
    App().mainloop()
