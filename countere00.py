import datetime as dt
import json
import os
from pathlib import Path
import queue
import shutil
import sys
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageTk, ImageDraw
from timer_logic import MAX_BLOCK_MINUTES, TimerEngine, duration_text, export_report
from cycle_log import DailyCycleLog, STATE_LABELS, STATUS_LABELS, PAUSED_STATES, parse, export_cycles

try:
    import pystray
except ImportError:
    pystray = None

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
try:
    import pygame.mixer
    pygame.mixer.init()
except Exception:
    pygame = None

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
ASSET_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
BG = "#1c1c1c"
FG = "white"
GREEN = "#4CAF50"
APP_NAME = "تایمر بلوک"


class WorkRestTimer(tk.Tk):
    def __init__(self, data_dir=None, enable_tray=True):
        super().__init__()
        self.data_dir = Path(data_dir) if data_dir else APP_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_dir / "settings.json"
        self.enable_tray = enable_tray
        self.tray = None
        self.commands = queue.Queue()
        self.closing = False
        self.dirty = False
        self.save_error = None
        self.last_save = time.monotonic()
        self.last_tray_title = None
        self.current_page = "work"
        self.settings_window = None
        self.title(APP_NAME)
        self.geometry("380x600")
        self.resizable(False, False)
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.bind("<Unmap>", self.on_minimize)
        try:
            self.iconbitmap(str(ASSET_DIR / "my_icon.ico"))
        except tk.TclError:
            pass
        try:
            settings = self.load_settings()
            self.engine = TimerEngine(settings.get("history"), settings.get("session"), settings.get("block_durations"))
            self.paused_mode = (settings.get("session") or {}).get("paused_mode")
            if self.paused_mode not in ("work", "rest"):
                if self.engine.rest_remaining > 0:
                    self.paused_mode = "rest"
                elif self.engine.work_started:
                    self.paused_mode = "work"
                else:
                    self.paused_mode = None
            self.cycles = DailyCycleLog(settings.get("daily_cycles"), dt.datetime.now(), self.paused_mode)
        except Exception as error:
            messagebox.showerror("خطای اطلاعات", f"خواندن اطلاعات قبلی ممکن نشد؛ فایل‌ها حفظ شدند.\n{error}", parent=self)
            self.destroy()
            raise
        self.alarm_sound_path = settings.get("alarm_sound")
        self.minimize_to_tray = tk.BooleanVar(value=settings.get("minimize_to_tray", True))
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.style.configure("TButton", background=BG, foreground=FG,
                             borderwidth=0, focuscolor=BG)
        self.style.map("TButton", background=[("active", "#333333")])
        self.load_icons()
        self.container = tk.Frame(self, bg=BG)
        self.container.pack(fill="both", expand=True)
        self.frames = {}
        self.time_labels = {}
        self.date_labels = {}
        self.control_frames = {}
        self.mute_buttons = {}
        for name, title in (("work", "work"), ("rest", "rest"),
                            ("total", "total work"), ("total_rest", "totall rest")):
            self.create_page(name, title)
        # Kept off the main pages so the original layout stays unchanged.
        self.status_label = tk.Label(self, text="", bg=BG, fg="#bbbbbb", font=("Segoe UI", 9))
        self.show_page("work")
        self.refresh()
        self.timer_id = self.after(250, self.pulse)
        self.save_settings()

    def load_settings(self):
        if not self.settings_path.exists():
            return {}
        try:
            with self.settings_path.open(encoding="utf-8-sig") as stream:
                settings = json.load(stream)
            TimerEngine(settings.get("history"), settings.get("session"), settings.get("block_durations"))
            DailyCycleLog.validate(settings.get("daily_cycles"))
            return settings
        except (ValueError, TypeError, AttributeError, KeyError):
            backup = self.settings_path.with_suffix(".json.bak")
            if not backup.exists():
                raise
            with backup.open(encoding="utf-8-sig") as stream:
                settings = json.load(stream)
            TimerEngine(settings.get("history"), settings.get("session"), settings.get("block_durations"))
            DailyCycleLog.validate(settings.get("daily_cycles"))
            # Keep the broken original for inspection before recovering the backup.
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(self.settings_path, self.data_dir / f"settings-damaged-{stamp}.json")
            shutil.copy2(backup, self.settings_path)
            messagebox.showwarning("بازیابی", "اطلاعات از آخرین نسخه پشتیبان بازیابی شد.", parent=self)
            return settings

    def load_icons(self):
        files = {"play": "play.png", "pause": "puse.png", "finish": "end of work.png",
                 "back_page": "back page.png", "next_page": "next page.png",
                 "settings": "set.png", "mute": "mute.png"}
        self.icons = {}
        for name, filename in files.items():
            size = 70 if name in ("play", "pause", "finish") else 40 if name in ("back_page", "next_page") else 30
            path = ASSET_DIR / filename
            if path.exists():
                with Image.open(path) as source:
                    picture = source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
            else:
                picture = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            self.icons[name] = ImageTk.PhotoImage(picture)
        path = ASSET_DIR / files["finish"]
        if path.exists():
            with Image.open(path) as source:
                picture = source.convert("RGBA").transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                self.icons["back_to_work"] = ImageTk.PhotoImage(picture.resize((70, 70), Image.Resampling.LANCZOS))
        else:
            self.icons["back_to_work"] = self.icons["finish"]

    def create_page(self, name, title):
        frame = tk.Frame(self.container, bg=BG)
        self.frames[name] = frame
        ttk.Button(frame, image=self.icons["settings"], command=self.open_settings).place(x=330, y=20)
        self.mute_buttons[name] = ttk.Button(frame, image=self.icons["mute"], command=self.stop_alarm)
        tk.Label(frame, text=title, bg=BG, fg=FG, font=("Segoe UI", 36)).pack(pady=60)
        if name == "work":
            timer_frame = tk.Frame(frame, bg=BG)
            timer_frame.pack(pady=40)
            self.overtime_plus_label = tk.Label(timer_frame, text="", bg=BG, fg=GREEN,
                                                font=("Segoe UI", 64, "bold"))
            self.overtime_plus_label.pack(side="left")
            self.time_labels[name] = tk.Label(timer_frame, bg=BG, fg=FG, font=("Segoe UI", 64, "bold"))
            self.time_labels[name].pack(side="left")
        else:
            self.time_labels[name] = tk.Label(frame, bg=BG, fg=FG, font=("Segoe UI", 64, "bold"))
            self.time_labels[name].pack(pady=40)
        pages = ("work", "rest", "total", "total_rest")
        index = pages.index(name)
        ttk.Button(frame, image=self.icons["back_page"],
                   command=lambda: self.show_page(pages[(index - 1) % 4])).place(x=20, rely=0.55)
        ttk.Button(frame, image=self.icons["next_page"],
                   command=lambda: self.show_page(pages[(index + 1) % 4])).place(x=320, rely=0.55)
        self.control_frames[name] = tk.Frame(frame, bg=BG)
        self.control_frames[name].pack(side="bottom", pady=50)
        if name == "work":
            self.play_btn = ttk.Button(self.control_frames[name], image=self.icons["play"], command=self.toggle_work)
            self.pause_btn = ttk.Button(self.control_frames[name], image=self.icons["pause"], command=self.stop_timer)
            self.end_work_btn = ttk.Button(self.control_frames[name], image=self.icons["finish"], command=self.go_to_rest)
        elif name == "rest":
            self.rest_toggle = ttk.Button(self.control_frames[name], image=self.icons["play"], command=self.toggle_rest)
            self.back_to_work_btn = ttk.Button(self.control_frames[name], image=self.icons["back_to_work"], command=self.go_to_work)

    def show_page(self, name):
        for frame in self.frames.values():
            frame.pack_forget()
        self.frames[name].pack(fill="both", expand=True)
        self.current_page = name
        self.update_controls()

    def update_controls(self):
        for button in (self.play_btn, self.pause_btn, self.end_work_btn):
            button.pack_forget()
        button = self.end_work_btn if self.engine.is_overtime else self.pause_btn if self.engine.mode == "work" else self.play_btn
        button.pack(pady=10)
        self.rest_toggle.pack_forget()
        self.back_to_work_btn.pack_forget()
        if self.engine.mode != "rest" and self.engine.rest_cycle > 0:
            if self.engine.rest_remaining <= 0:
                self.back_to_work_btn.pack(pady=10)
            else:
                self.rest_toggle.pack(pady=10)

    def refresh(self):
        today = dt.date.today().isoformat()
        row = self.engine.daily(today)
        work = self.engine.overtime if self.engine.is_overtime else self.engine.work_remaining
        self.time_labels["work"].config(text=duration_text(work), fg=FG)
        self.overtime_plus_label.config(text="+" if self.engine.is_overtime else "")
        rest_display = self.engine.rest_remaining
        if self.engine.rest_cycle == 0 and rest_display == 0:
            rest_display = self.engine.next_rest_duration
        self.time_labels["rest"].config(text=duration_text(rest_display))
        self.time_labels["total"].config(text=duration_text(row["total"]))
        self.time_labels["total_rest"].config(text=duration_text(row["rest"]))
        self.update_controls()
        state = {"work": "کار در حال ثبت است", "rest": "استراحت در حال ثبت است", None: "تایمر متوقف است"}[self.engine.mode]
        self.status_label.config(text=self.save_error or state, fg="#ff9999" if self.save_error else "#bbbbbb")
        if self.save_error:
            self.status_label.place(x=10, y=570, width=360)
        else:
            self.status_label.place_forget()
        if self.tray:
            tray_title = f"{APP_NAME} | {self.engine.mode or 'Paused'} | {duration_text(work if self.engine.mode == 'work' else self.engine.rest_remaining)}"
            if tray_title != self.last_tray_title:
                self.tray.title = tray_title
                self.last_tray_title = tray_title

    def advance(self, now=None):
        now = now or dt.datetime.now()
        previous = self.engine.last_update
        # Journal exact countdown boundaries even when the GUI callback is late.
        if previous and self.engine.mode == "rest":
            finish = previous + dt.timedelta(seconds=self.engine.rest_remaining)
            if now >= finish:
                self.cycles.finish_rest(finish)
                self.paused_mode = None
        elif previous and self.engine.mode == "work" and not self.engine.is_overtime:
            finish = previous + dt.timedelta(seconds=self.engine.work_remaining)
            if now >= finish:
                self.cycles.set_state("overtime", finish)
        self.dirty = self.cycles.advance(now) or self.dirty
        events = self.engine.advance(now)
        if events:
            self.play_alarm()
            if self.tray:
                try:
                    self.tray.notify("پایان بلوک کار" if "work_finished" in events else "پایان بلوک استراحت", APP_NAME)
                except Exception:
                    pass

    def pulse(self):
        self.timer_id = None
        if self.closing:
            return
        self.advance()
        while not self.commands.empty():
            action = self.commands.get_nowait()
            if action == "show":
                self.restore_window()
            elif action == "pause":
                self.stop_timer()
            elif action == "exit":
                self.exit_app()
                if self.closing:
                    return
        self.refresh()
        if self.dirty and time.monotonic() - self.last_save >= 10:
            self.save_settings()
        self.timer_id = self.after(250, self.pulse)

    def toggle_work(self):
        if self.engine.mode == "work":
            self.stop_timer()
        else:
            now = dt.datetime.now()
            self.advance(now)
            self.stop_alarm()
            self.engine.start("work", now)
            self.cycles.start_work(now, self.engine.is_overtime)
            self.paused_mode = "work"
            self.dirty = True
            self.refresh()
            self.save_settings()

    def toggle_rest(self):
        if self.engine.mode == "rest":
            self.stop_timer()
        elif self.engine.rest_remaining > 0:
            now = dt.datetime.now()
            self.advance(now)
            self.stop_alarm()
            self.engine.start("rest", now)
            self.cycles.start_rest(now)
            self.paused_mode = "rest"
            self.dirty = True
            self.refresh()
            self.save_settings()

    def stop_timer(self):
        now = dt.datetime.now()
        self.advance(now)
        self.paused_mode = self.engine.mode or self.paused_mode
        self.engine.pause(now)
        self.cycles.pause(self.paused_mode, now)
        self.stop_alarm()
        self.dirty = True
        self.refresh()
        self.save_settings()

    def go_to_rest(self):
        now = dt.datetime.now()
        self.advance(now)
        self.stop_alarm()
        self.engine.begin_rest(now)
        self.cycles.start_rest(now, new_rest=True)
        self.paused_mode = "rest"
        self.dirty = True
        self.show_page("rest")
        self.refresh()
        self.save_settings()

    def go_to_work(self):
        self.stop_timer()
        self.show_page("work")

    def save_settings(self, show_errors=False, closing=False):
        self.advance()
        session = self.engine.session()
        session["paused_mode"] = self.paused_mode
        settings = {"version": 4, "alarm_sound": self.alarm_sound_path,
                    "history": self.engine.history, "session": session,
                    "block_durations": self.engine.block_durations,
                    "daily_cycles": self.cycles.snapshot(closed=closing),
                    "minimize_to_tray": self.minimize_to_tray.get()}
        temporary = self.settings_path.with_suffix(".json.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(settings, stream, ensure_ascii=False, indent=4)
                stream.flush()
                os.fsync(stream.fileno())
            if self.settings_path.exists():
                shutil.copy2(self.settings_path, self.settings_path.with_suffix(".json.bak"))
            os.replace(temporary, self.settings_path)
            self.dirty = False
            self.save_error = None
            self.last_save = time.monotonic()
        except OSError as error:
            self.save_error = "خطای ذخیره؛ مجوز پوشه را بررسی کنید"
            self.last_save = time.monotonic()
            self.status_label.config(text=self.save_error, fg="#ff9999")
            if show_errors:
                messagebox.showerror("ذخیره نشد", str(error), parent=self)
            return False
        return True

    def update_excel_log(self):
        """Update every known date; keep older workbook rows absent from JSON."""
        from openpyxl import Workbook, load_workbook
        filename = self.data_dir / "total work data.xlsx"
        temporary = self.data_dir / "total work data.tmp.xlsx"
        workbook = load_workbook(filename) if filename.exists() else Workbook()
        try:
            sheet = workbook.active
            sheet.title = "Work Log"
            for column, header in enumerate(("تاریخ", "کار مجموع", "میزان اضافه کاری", "استراحت مجموع"), 1):
                sheet.cell(1, column, header)
            rows = {}
            for row in sheet.iter_rows(min_row=2, max_col=1):
                value = row[0].value
                key = value.date().isoformat() if isinstance(value, dt.datetime) else value.isoformat() if isinstance(value, dt.date) else str(value)
                rows[key] = row[0].row
            for day, values in sorted(self.engine.history.items()):
                number = rows.get(day, sheet.max_row + 1)
                sheet.cell(number, 1, day)
                for column, key in enumerate(("total", "overtime", "rest"), 2):
                    sheet.cell(number, column, duration_text(values[key]))
            for column in "ABCD":
                sheet.column_dimensions[column].width = 24
            workbook.save(temporary)
            os.replace(temporary, filename)
        finally:
            workbook.close()
            if temporary.exists():
                temporary.unlink()

    def export_hours(self):
        self.save_settings(show_errors=True)
        filename = filedialog.asksaveasfilename(parent=self, title="خروجی ساعت‌ها", defaultextension=".xlsx",
                    initialfile=f"hours-{dt.date.today().isoformat()}.xlsx",
                    filetypes=[("Excel", "*.xlsx"), ("CSV", "*.csv")])
        if filename:
            target = Path(filename).resolve()
            if target in (self.settings_path.resolve(), (self.data_dir / "total work data.xlsx").resolve()):
                messagebox.showerror("نام فایل", "برای گزارش یک نام جدید انتخاب کنید.", parent=self)
                return
            try:
                self.advance()
                export_report(target, self.engine.history, self.cycles)
                messagebox.showinfo("خروجی", f"گزارش ذخیره شد:\n{filename}", parent=self)
            except Exception as error:
                messagebox.showerror("خروجی ذخیره نشد", str(error), parent=self)

    def open_settings(self):
        self.save_settings()
        if self.settings_window and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        popup_bg = "#2b2b2b"
        window = self.settings_window = tk.Toplevel(self, bg=popup_bg)
        window.title("تنظیمات")
        pos_x = self.winfo_x() + self.winfo_width() // 2 - 175
        pos_y = self.winfo_y() + self.winfo_height() // 2 - 245
        window.geometry(f"+{pos_x}+{pos_y}")
        window.minsize(350, 0)
        window.transient(self)
        window.grab_set()
        self.add_block_settings(window, popup_bg)
        history_labels = {}
        ttk.Button(window, text="افزودن دستی زمان کار",
                   command=lambda: self.open_manual_work(window, history_labels)).pack(pady=(8, 0))
        ttk.Separator(window, orient="horizontal").pack(fill="x", pady=10, padx=20)
        tk.Label(window, text="تنظیمات صدا", bg=popup_bg, fg=GREEN,
                 font=("Segoe UI", 12, "bold")).pack(pady=(10, 5))
        self.sound_label = tk.Label(window, text=Path(self.alarm_sound_path).name if self.alarm_sound_path else "انتخاب نشده",
                                    bg=popup_bg, fg="#cccccc", font=("Segoe UI", 10))
        self.sound_label.pack(pady=5)
        ttk.Button(window, text="انتخاب فایل...", command=self.select_sound).pack(pady=5)
        ttk.Separator(window, orient="horizontal").pack(fill="x", pady=15, padx=20)
        tk.Label(window, text="تاریخچه ۷ روز گذشته", bg=popup_bg, fg=GREEN,
                 font=("Segoe UI", 12, "bold")).pack(pady=(5, 10))
        history_frame = tk.Frame(window, bg=popup_bg)
        history_frame.pack(fill="both", expand=True, padx=20)
        today = dt.date.today()
        for index in range(7):
            day = (today - dt.timedelta(days=index)).isoformat()
            values = self.engine.daily(day)
            row = tk.Frame(history_frame, bg=popup_bg)
            row.pack(fill="x", pady=2)
            color = FG if index else "#FFC107"
            tk.Label(row, text=day if index else "امروز", bg=popup_bg, fg=color,
                     font=("Segoe UI", 10)).pack(side="left")
            history_labels[day] = tk.Label(row, text=duration_text(values["total"]), bg=popup_bg, fg=color,
                                           font=("Segoe UI", 10, "bold"))
            history_labels[day].pack(side="right")
        ttk.Button(window, text="امکانات بیشتر...", command=self.open_more_options).pack(pady=(5, 10))

    def open_manual_work(self, parent, history_labels):
        popup_bg = "#2b2b2b"
        window = tk.Toplevel(parent, bg=popup_bg)
        window.title("افزودن دستی زمان کار")
        window.transient(parent)
        window.resizable(False, False)
        window.grab_set()

        def close():
            window.destroy()
            parent.grab_set()

        window.protocol("WM_DELETE_WINDOW", close)
        window.bind("<Escape>", lambda event: close())
        fields = tk.Frame(window, bg=popup_bg)
        fields.pack(fill="x", padx=20, pady=(14, 4))
        date = tk.StringVar(window, value=dt.date.today().isoformat())
        hours = tk.StringVar(window, value="0")
        minutes = tk.StringVar(window, value="0")
        for row, (label, value) in enumerate((
            ("تاریخ میلادی (YYYY-MM-DD)", date), ("ساعت", hours), ("دقیقه", minutes),
        )):
            ttk.Entry(fields, textvariable=value, width=15).grid(row=row, column=0, sticky="ew", pady=4)
            tk.Label(fields, text=label, bg=popup_bg, fg=FG).grid(row=row, column=1, sticky="e", padx=(12, 0))
        feedback = tk.Label(window, bg=popup_bg, wraplength=295)

        def save():
            digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
            day = date.get().strip().translate(digits)
            try:
                date_value = dt.date.fromisoformat(day)
                if day != date_value.isoformat() or date_value > dt.date.today():
                    raise ValueError
            except ValueError:
                feedback.config(text="تاریخ امروز یا قبل را با قالب YYYY-MM-DD وارد کنید.", fg="#ff9999")
                return
            try:
                duration = [value.get().strip() or "0" for value in (hours, minutes)]
                if not all(value.isdecimal() for value in duration):
                    raise ValueError
                had_history = day in self.engine.history
                seconds = self.engine.add_manual_work(day, *map(int, duration))
            except ValueError:
                feedback.config(text="زمان را از ۱ دقیقه تا ۲۴ ساعت وارد کنید. دقیقه باید بین ۰ و ۵۹ باشد.",
                                fg="#ff9999")
                return
            if not self.save_settings():
                values = self.engine.history[day]
                values["total"] -= seconds
                if not had_history and not any(values.values()):
                    del self.engine.history[day]
                feedback.config(text="ذخیره انجام نشد. مجوز پوشهٔ برنامه را بررسی کنید.", fg="#ff9999")
                return
            if day in history_labels:
                history_labels[day].config(text=duration_text(self.engine.daily(day)["total"]))
            self.refresh()
            hours.set("0")
            minutes.set("0")
            feedback.config(text=f"{duration_text(seconds)} به کار مجموع روز {day} اضافه شد.", fg=GREEN)

        buttons = tk.Frame(window, bg=popup_bg)
        buttons.pack(pady=(6, 0))
        ttk.Button(buttons, text="ثبت زمان", command=save).pack(side="right", padx=4)
        ttk.Button(buttons, text="بستن", command=close).pack(side="right", padx=4)
        feedback.pack(padx=16, pady=(4, 10))

    def add_block_settings(self, window, popup_bg):
        fields = tk.Frame(window, bg=popup_bg)
        fields.pack(fill="x", padx=20, pady=(10, 0))
        fields.columnconfigure(0, weight=1)
        durations = self.engine.block_durations
        work = tk.StringVar(window, value=str(durations["work_minutes"]))
        rests = tk.StringVar(window, value="، ".join(map(str, durations["rest_minutes"])))
        for row, (label, value) in enumerate((
            ("بلوک کار (دقیقه)", work),
            ("بلوک‌های استراحت (دقیقه)", rests),
        )):
            ttk.Entry(fields, textvariable=value, width=18).grid(row=row, column=0, sticky="ew", pady=3)
            tk.Label(fields, text=label, bg=popup_bg, fg=FG).grid(row=row, column=1, sticky="e", padx=(10, 0))
        tk.Label(window, text="مدت‌های استراحت را با ویرگول جدا کنید تا به‌ترتیب تکرار شوند.",
                 bg=popup_bg, fg="#cccccc", wraplength=310).pack(padx=20, pady=(3, 0))
        feedback = tk.Label(window, bg=popup_bg, fg=GREEN, wraplength=310)

        def save_blocks():
            work_text = work.get().strip()
            rest_values = [value.strip() for value in rests.get().replace("،", ",").split(",")]
            try:
                if not all(value.isdecimal() for value in (work_text, *rest_values)):
                    raise ValueError
                self.advance()
                self.engine.configure_blocks(int(work_text), [int(value) for value in rest_values])
            except ValueError:
                feedback.config(text=f"برای هر بلوک یک عدد صحیح از ۱ تا {MAX_BLOCK_MINUTES} وارد کنید.", fg="#ff9999")
                return
            self.dirty = True
            saved = self.save_settings(show_errors=True)
            self.refresh()
            feedback.config(text="مدت بلوک‌ها ذخیره شد." if saved else "ذخیرهٔ مدت بلوک‌ها انجام نشد.",
                            fg=GREEN if saved else "#ff9999")

        ttk.Button(window, text="ذخیرهٔ مدت بلوک‌ها", command=save_blocks).pack(pady=(5, 0))
        feedback.pack(padx=20)

    def open_more_options(self):
        popup_bg = "#2b2b2b"
        window = tk.Toplevel(self, bg=popup_bg)
        window.title("امکانات بیشتر")
        window.geometry("350x365")
        window.transient(self.settings_window or self)
        window.grab_set()

        def close():
            window.destroy()
            if self.settings_window and self.settings_window.winfo_exists():
                self.settings_window.grab_set()

        window.protocol("WM_DELETE_WINDOW", close)
        tk.Label(window, text="امکانات بیشتر", bg=popup_bg, fg=GREEN,
                 font=("Segoe UI", 12, "bold")).pack(pady=15)
        ttk.Button(window, text="خروجی ساعت‌ها · Excel / CSV", command=self.export_hours).pack(pady=7)
        ttk.Button(window, text="تاریخچه کامل", command=self.open_full_history).pack(pady=7)
        ttk.Button(window, text="سیکل‌های کامل روزانه", command=self.open_daily_cycles).pack(pady=7)
        tk.Checkbutton(window, text="پس‌زمینه هنگام کوچک کردن پنجره", variable=self.minimize_to_tray,
                       command=lambda: self.save_settings(), bg=popup_bg, fg=FG, selectcolor="#333333",
                       activebackground=popup_bg, activeforeground=FG).pack(pady=10)

        def hide():
            close()
            self.hide_to_tray()

        def exit_all():
            close()
            self.exit_app()

        ttk.Button(window, text="پس‌زمینه", command=hide).pack(pady=7)
        ttk.Button(window, text="خروج کامل", command=exit_all).pack(pady=7)

    def open_daily_cycles(self):
        self.save_settings()
        window = tk.Toplevel(self, bg=BG)
        window.title("سیکل‌های کامل روزانه")
        window.geometry("1060x700")
        window.minsize(900, 620)
        window.transient(self)
        previous_grab = self.grab_current()
        window.grab_set()
        selected_day = tk.StringVar(value=dt.date.today().isoformat())
        toolbar = tk.Frame(window, bg=BG)
        toolbar.pack(fill="x", padx=16, pady=12)
        tk.Label(toolbar, text="سیکل‌های کامل روزانه", bg=BG, fg=GREEN,
                 font=("Segoe UI", 15, "bold")).pack(side="right")
        dates = ttk.Combobox(toolbar, textvariable=selected_day, state="readonly", width=14)
        dates.pack(side="left")
        totals_label = tk.Label(window, bg=BG, fg=FG, font=("Segoe UI", 11), justify="center")
        totals_label.pack(fill="x", padx=12, pady=6)
        info_label = tk.Label(window, bg=BG, fg="#bbbbbb", font=("Segoe UI", 10))
        info_label.pack(fill="x", padx=12, pady=4)
        chart = tk.Canvas(window, height=90, bg=BG, highlightthickness=0)
        chart.pack(fill="x", padx=24, pady=4)
        detail_label = tk.Label(window, text="برای دیدن جزئیات روی نوار زمانی حرکت کنید.", bg=BG,
                                fg="#cccccc", font=("Segoe UI", 10))
        detail_label.pack(fill="x", padx=12, pady=4)
        tk.Label(window, text="سبز: کار · آبی: استراحت · زرد: توقف · خاکستری: برنامه بسته · بنفش: ثبت‌نشده",
                 bg=BG, fg="#bbbbbb", font=("Segoe UI", 10)).pack(pady=3)
        tabs = ttk.Notebook(window)
        tabs.pack(fill="both", expand=True, padx=16, pady=8)

        def make_table(title, columns):
            frame = tk.Frame(tabs, bg=BG)
            tabs.add(frame, text=title)
            table = ttk.Treeview(frame, columns=[name for name, label, width in columns], show="headings")
            for name, label, width in columns:
                table.heading(name, text=label)
                table.column(name, width=width, minwidth=65, anchor="center")
            vertical = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
            horizontal = ttk.Scrollbar(frame, orient="horizontal", command=table.xview)
            table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
            vertical.pack(side="right", fill="y")
            horizontal.pack(side="bottom", fill="x")
            table.pack(fill="both", expand=True)
            return table

        intervals_table = make_table("ترتیب کار، استراحت و توقف", [
            ("start", "شروع", 105), ("end", "پایان", 105), ("state", "وضعیت", 280),
            ("duration", "مدت", 110), ("cycle", "سیکل روز", 90)])
        cycles_table = make_table("سیکل‌های روز", [
            ("cycle", "سیکل", 65), ("start", "شروع", 95), ("end", "پایان", 95),
            ("work", "کار", 100), ("rest", "استراحت", 100), ("stop", "توقف", 100),
            ("offline", "بسته / ثبت‌نشده", 130), ("status", "وضعیت", 130)])
        for state, color in (("work", "#15452c"), ("overtime", "#15452c"), ("rest", "#183f58"),
                             ("work_paused", "#54451d"), ("rest_paused", "#54451d"), ("stopped", "#54451d")):
            intervals_table.tag_configure(state, background=color, foreground=FG)

        def time_text(value):
            parsed = parse(value)
            return "24:00:00" if parsed.date().isoformat() != selected_day.get() else parsed.strftime("%H:%M:%S")

        def update_table(table, rows):
            old_view = table.yview()
            wanted = set()
            for index, (values, tags) in enumerate(rows):
                identity = str(index)
                wanted.add(identity)
                if table.exists(identity):
                    table.item(identity, values=values, tags=tags)
                else:
                    table.insert("", "end", iid=identity, values=values, tags=tags)
            for identity in table.get_children():
                if identity not in wanted:
                    table.delete(identity)
            if old_view:
                table.yview_moveto(old_view[0])

        def render():
            if not window.winfo_exists():
                return
            self.advance()
            day = selected_day.get()
            dates.configure(values=sorted(set(self.cycles.days) | {dt.date.today().isoformat()}, reverse=True))
            summary = self.cycles.summary(day)
            totals_label.configure(text=f"کار: {duration_text(summary['work'])}     استراحت: {duration_text(summary['rest'])}     "
                                        f"توقف هر دو تایمر: {duration_text(summary['stopped'])}     سیکل کامل: {summary['complete_cycles']}")
            info_label.configure(text=f"سهم کار در زمان ثبت‌شده: {summary['work_percent']:.1f}%   ·   "
                                      f"برنامه بسته: {duration_text(summary['offline'])}   ·   ثبت‌نشده: {duration_text(summary['unrecorded'])}\n"
                                      "هر سیکل کامل شامل یک بخش کار و پایان استراحت است؛ بخش‌های خالی نوار، سابقه ثبت‌شده ندارند.")
            cycle_rows = self.cycles.cycle_rows(day)
            cycle_numbers = {row["id"]: number for number, row in enumerate(cycle_rows, 1)}
            segments = self.cycles.days.get(day, [])
            interval_rows = []
            chart.delete("all")
            width = max(100, chart.winfo_width())
            left, right = 12, width - 12
            chart.create_rectangle(left, 12, right, 42, fill="#252525", outline="")
            midnight = dt.datetime.combine(dt.date.fromisoformat(day), dt.time())
            for index, segment in enumerate(segments):
                seconds = (parse(segment["end"]) - parse(segment["start"])).total_seconds()
                label = STATE_LABELS[segment["state"]]
                interval_rows.append(([time_text(segment["start"]), time_text(segment["end"]), label,
                                       duration_text(seconds), cycle_numbers.get(segment.get("cycle_id"), "—")], (segment["state"],)))
                start_x = left + (parse(segment["start"]) - midnight).total_seconds() / 86400 * (right - left)
                end_x = left + (parse(segment["end"]) - midnight).total_seconds() / 86400 * (right - left)
                state = segment["state"]
                color = "#4CAF50" if state in ("work", "overtime") else "#459ee6" if state == "rest" else "#e0b64b" if state in PAUSED_STATES else "#777777" if state == "offline" else "#a47ac5"
                tag = f"segment-{index}"
                chart.create_rectangle(start_x, 12, end_x, 42, fill=color, outline="", tags=(tag,))
                description = f"{time_text(segment['start'])} — {time_text(segment['end'])}   ·   {label}   ·   {duration_text(seconds)}"
                chart.tag_bind(tag, "<Enter>", lambda event, text=description: detail_label.configure(text=text))
            for hour in (0, 6, 12, 18, 24):
                x = left + hour / 24 * (right - left)
                chart.create_text(x, 60, text=f"{hour:02}:00", fill="#bbbbbb", anchor="w" if hour == 0 else "e" if hour == 24 else "center")
            update_table(intervals_table, interval_rows)
            update_table(cycles_table, [([number, time_text(row["start"]), time_text(row["end"]),
                                        duration_text(row["work"]), duration_text(row["rest"]), duration_text(row["stopped"]),
                                        duration_text(row["offline"] + row["unrecorded"]), STATUS_LABELS[row["status"]]], ())
                                       for number, row in enumerate(cycle_rows, 1)])

        def save_now():
            if self.save_settings(show_errors=True):
                save_note.set(f"ذخیره شد · {dt.datetime.now():%H:%M:%S}")
            render()

        def export_day():
            self.save_settings(show_errors=True)
            day = selected_day.get()
            filename = filedialog.asksaveasfilename(parent=window, title="ذخیره سیکل‌های روزانه", defaultextension=".xlsx",
                        initialfile=f"daily-cycles-{day}.xlsx", filetypes=[("Excel", "*.xlsx"), ("CSV", "*.csv")])
            if filename:
                try:
                    target = Path(filename).resolve()
                    if target in (self.settings_path.resolve(), (self.data_dir / "total work data.xlsx").resolve()):
                        raise ValueError("برای گزارش یک نام جدید انتخاب کنید.")
                    self.advance()
                    export_cycles(target, self.cycles, day)
                    messagebox.showinfo("ذخیره شد", f"گزارش روز {day} ذخیره شد.", parent=window)
                except Exception as error:
                    messagebox.showerror("خروجی ذخیره نشد", str(error), parent=window)

        footer = tk.Frame(window, bg=BG)
        footer.pack(fill="x", padx=16, pady=(0, 12))
        save_note = tk.StringVar(value="ذخیره خودکار هر ۱۰ ثانیه، حتی هنگام توقف")
        ttk.Button(footer, text="ذخیره اکنون", command=save_now).pack(side="right", padx=6)
        ttk.Button(footer, text="خروجی روز انتخاب‌شده · Excel / CSV", command=export_day).pack(side="right", padx=6)
        tk.Label(footer, textvariable=save_note, bg=BG, fg="#bbbbbb").pack(side="left")
        dates.bind("<<ComboboxSelected>>", lambda event: render())
        refresh_id = None

        def refresh_live():
            nonlocal refresh_id
            render()
            refresh_id = window.after(1000, refresh_live)

        def close():
            if refresh_id:
                window.after_cancel(refresh_id)
            self.save_settings()
            window.destroy()
            if previous_grab and previous_grab.winfo_exists():
                previous_grab.grab_set()

        window.protocol("WM_DELETE_WINDOW", close)
        window.after_idle(refresh_live)

    def open_full_history(self):
        self.advance()
        window = tk.Toplevel(self, bg="#2b2b2b")
        window.title("تاریخچه کامل")
        window.geometry("760x400")
        window.transient(self)
        previous_grab = self.grab_current()
        window.grab_set()

        def close():
            window.destroy()
            if previous_grab and previous_grab.winfo_exists():
                previous_grab.grab_set()

        window.protocol("WM_DELETE_WINDOW", close)
        tk.Label(window, text="اضافه‌کاری بخشی از کار مجموع است", bg="#2b2b2b", fg=GREEN).pack(pady=10)
        table_frame = tk.Frame(window, bg=BG)
        table_frame.pack(fill="both", expand=True, padx=14, pady=10)
        table = ttk.Treeview(table_frame, columns=("date", "work", "extra", "rest"), show="headings", height=10)
        for name, label in (("date", "تاریخ"), ("work", "کار مجموع"), ("extra", "اضافه‌کاری"), ("rest", "استراحت")):
            table.heading(name, text=label)
            table.column(name, width=165, anchor="center")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        table.config(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        for day, values in sorted(self.engine.history.items(), reverse=True):
            table.insert("", "end", values=[day] + [duration_text(values[key]) for key in ("total", "overtime", "rest")])
        ttk.Button(window, text="خروجی Excel / CSV", command=self.export_hours).pack(pady=(0, 10))

    def select_sound(self):
        filename = filedialog.askopenfilename(parent=self.settings_window, filetypes=[("Sound", "*.mp3 *.wav"), ("All", "*.*")])
        if filename:
            self.alarm_sound_path = filename
            self.sound_label.config(text=Path(filename).name)
            self.save_settings(show_errors=True)
            self.play_alarm()

    def play_alarm(self):
        if pygame and self.alarm_sound_path and Path(self.alarm_sound_path).exists():
            try:
                pygame.mixer.music.load(self.alarm_sound_path)
                pygame.mixer.music.play()
                for button in self.mute_buttons.values():
                    button.place(x=330, y=60)
                return
            except Exception:
                pass
        self.bell()

    def stop_alarm(self):
        if pygame:
            pygame.mixer.music.stop()
        for button in self.mute_buttons.values():
            button.place_forget()

    def on_minimize(self, event):
        if event.widget is self and self.state() == "iconic" and self.minimize_to_tray.get():
            self.after(0, self.hide_to_tray)

    def hide_to_tray(self):
        if not self.enable_tray or not pystray:
            self.iconify()
            return
        if self.tray is None:
            try:
                path = ASSET_DIR / "my_icon.ico"
                if path.exists():
                    with Image.open(path) as source:
                        picture = source.convert("RGBA").resize((64, 64))
                else:
                    picture = Image.new("RGBA", (64, 64), "#247d64")
                    ImageDraw.Draw(picture).ellipse((12, 12, 52, 52), outline="white", width=4)
                menu = pystray.Menu(
                    pystray.MenuItem("Show timer / نمایش", lambda icon, item: self.commands.put("show"), default=True),
                    pystray.MenuItem("Pause / توقف", lambda icon, item: self.commands.put("pause")),
                    pystray.MenuItem("Exit / خروج کامل", lambda icon, item: self.commands.put("exit")))
                self.tray = pystray.Icon("block_timer", picture, APP_NAME, menu)
                self.tray.run_detached()
            except Exception as error:
                if self.tray:
                    try:
                        self.tray.stop()
                    except Exception:
                        pass
                self.tray = None
                self.deiconify()
                messagebox.showerror("پس‌زمینه", str(error), parent=self)
                return
        if self.save_settings(show_errors=True):
            if self.settings_window and self.settings_window.winfo_exists():
                self.settings_window.destroy()
            self.withdraw()

    def restore_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def exit_app(self):
        if self.closing:
            return
        if not self.save_settings(show_errors=True):
            self.restore_window()
            return
        try:
            self.update_excel_log()
        except Exception as error:
            self.restore_window()
            messagebox.showwarning("فایل اکسل", f"اطلاعات در settings.json ذخیره شد، اما اکسل به‌روز نشد.\nاگر اکسل باز است آن را ببندید؛ خروجی جدید هم در دسترس است.\n{error}", parent=self)
        if not self.save_settings(show_errors=True, closing=True):
            self.restore_window()
            return
        self.closing = True
        if self.timer_id:
            self.after_cancel(self.timer_id)
        self.stop_alarm()
        if self.tray:
            self.tray.stop()
        self.destroy()


def main():
    # Two copies must never overwrite the same daily history.
    mutex = None
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import hashlib
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        identity = hashlib.sha256(str(APP_DIR).lower().encode()).hexdigest()[:24]
        mutex = kernel.CreateMutexW(None, False, "Local\\WorkRestTimer-" + identity)
        if ctypes.get_last_error() == 183:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("برنامه در حال اجراست", "برنامه از قبل باز است. آیکون آن را کنار ساعت ویندوز باز کنید.")
            root.destroy()
            kernel.CloseHandle(mutex)
            return
    try:
        WorkRestTimer().mainloop()
    finally:
        if mutex:
            kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
