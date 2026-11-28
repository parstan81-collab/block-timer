"""Daily timer accounting, independent of the desktop UI."""
import csv
import datetime as dt
import math
from pathlib import Path


def duration_text(seconds):
    seconds = max(0, int(float(seconds) + 0.000001))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def normalize_history(history):
    result = {}
    for day, value in history.items():
        dt.date.fromisoformat(day)
        if isinstance(value, (int, float)):
            value = {"total": value}
        result[day] = {}
        for key in ("total", "overtime", "rest"):
            number = float(value.get(key, 0))
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"Invalid duration for {day}: {key}")
            result[day][key] = number
    return result


class TimerEngine:
    def __init__(self, history=None, session=None):
        self.history = normalize_history(history or {})
        session = session or {}
        self.work_remaining = max(0, float(session.get("work_remaining", 3600)))
        self.overtime = max(0, float(session.get("overtime", 0)))
        self.rest_remaining = max(0, float(session.get("rest_remaining", 0)))
        self.rest_cycle = max(0, int(session.get("rest_cycle", 0)))
        self.is_overtime = bool(session.get("is_overtime", False))
        self.mode = None
        self.last_update = None

    def daily(self, day):
        return self.history.get(day, {"total": 0, "overtime": 0, "rest": 0})

    def record(self, start, end, key):
        """Split a half-open interval [start, end) at each local midnight."""
        while start < end:
            midnight = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time())
            boundary = min(end, midnight)
            row = self.history.setdefault(start.date().isoformat(),
                                          {"total": 0, "overtime": 0, "rest": 0})
            row[key] += (boundary - start).total_seconds()
            start = boundary

    def advance(self, now):
        events = []
        if self.mode is None or self.last_update is None:
            return events
        start = self.last_update
        self.last_update = now
        if now <= start:
            return events
        elapsed = (now - start).total_seconds()
        if self.mode == "work":
            regular = min(elapsed, self.work_remaining) if not self.is_overtime else 0
            self.record(start, now, "total")
            self.work_remaining = max(0, self.work_remaining - regular)
            if not self.is_overtime and self.work_remaining <= 0:
                self.is_overtime = True
                events.append("work_finished")
            extra = elapsed - regular
            if extra > 0:
                self.overtime += extra
                self.record(start + dt.timedelta(seconds=regular), now, "overtime")
        elif self.mode == "rest":
            elapsed = min(elapsed, self.rest_remaining)
            self.record(start, start + dt.timedelta(seconds=elapsed), "rest")
            self.rest_remaining = max(0, self.rest_remaining - elapsed)
            if self.rest_remaining <= 0:
                self.mode = None
                events.append("rest_finished")
        return events

    def start(self, mode, now):
        self.advance(now)
        self.mode = mode
        self.last_update = now

    def pause(self, now):
        events = self.advance(now)
        self.mode = None
        self.last_update = None
        return events

    def begin_rest(self, now):
        self.pause(now)
        self.work_remaining = 3600
        self.overtime = 0
        self.is_overtime = False
        self.rest_remaining = 900 if self.rest_cycle % 2 == 0 else 1800
        self.rest_cycle += 1
        self.start("rest", now)

    def session(self):
        # Restart paused: time while the program was closed is never charged.
        return {key: getattr(self, key) for key in
                ("work_remaining", "overtime", "rest_remaining", "rest_cycle", "is_overtime")}


HEADERS = ["تاریخ", "کار مجموع", "میزان اضافه کاری", "استراحت مجموع"]


def export_report(filename, history, cycle_log=None):
    """Excel stores numeric durations so totals, sorting and charts work."""
    history = normalize_history(history)
    path = Path(filename)
    if path.suffix.lower() == ".csv":
        with path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(HEADERS)
            for day, values in sorted(history.items()):
                writer.writerow([day] + [duration_text(values[key]) for key in
                                        ("total", "overtime", "rest")])
        return
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hours"
    sheet.sheet_view.rightToLeft = True
    sheet.append(HEADERS)
    for day, values in sorted(history.items()):
        sheet.append([dt.date.fromisoformat(day)] +
                     [values[key] / 86400 for key in ("total", "overtime", "rest")])
    last_data_row = sheet.max_row
    sheet.auto_filter.ref = f"A1:D{last_data_row}"
    sheet.append(["مجموع"] + [f"=SUM({column}2:{column}{last_data_row})"
                              if last_data_row >= 2 else 0 for column in "BCD"])
    for row in sheet.iter_rows(min_row=2):
        row[0].number_format = "yyyy-mm-dd"
        for cell in row[1:]:
            cell.number_format = "[h]:mm:ss"
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="247D64")
        cell.alignment = Alignment(horizontal="center")
    for cell in sheet[sheet.max_row]:
        cell.font = Font(bold=True)
    for column in "ABCD":
        sheet.column_dimensions[column].width = 24
    sheet.freeze_panes = "B2"
    if cycle_log is not None:
        from cycle_log import append_cycle_sheets
        append_cycle_sheets(workbook, cycle_log)
    workbook.save(path)
