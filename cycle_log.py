"""Persistent daily work/rest/pause intervals and completed work-rest cycles."""
import copy
import csv
import datetime as dt
from pathlib import Path
import uuid

from timer_logic import duration_text


STATE_LABELS = {
    "work": "کار", "overtime": "اضافه‌کاری", "rest": "استراحت",
    "work_paused": "توقف کار · هر دو تایمر متوقف", "rest_paused": "توقف استراحت · هر دو تایمر متوقف",
    "stopped": "هر دو تایمر متوقف", "offline": "برنامه بسته", "unrecorded": "ثبت‌نشده پس از قطع برنامه",
}
STATUS_LABELS = {"open": "در جریان", "complete": "کامل", "incomplete": "ناتمام", "partial": "بخشی از سیکل"}
PAUSED_STATES = {"work_paused", "rest_paused", "stopped"}


def stamp(value):
    return value.isoformat(timespec="microseconds")


def parse(value):
    result = dt.datetime.fromisoformat(value)
    if result.tzinfo is not None:
        raise ValueError("Cycle times must use the computer's local time")
    return result


class DailyCycleLog:
    @staticmethod
    def validate(payload):
        if payload is None:
            return
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("Invalid daily cycle history")
        cycles = payload["cycles"]
        if not isinstance(cycles, dict):
            raise ValueError("Invalid cycle list")
        for cycle in cycles.values():
            parse(cycle["started_at"])
            if cycle["phase"] not in ("work", "rest") or cycle["status"] not in STATUS_LABELS:
                raise ValueError("Invalid cycle state")
            if cycle.get("completed_at"):
                parse(cycle["completed_at"])
        for day, segments in payload["days"].items():
            dt.date.fromisoformat(day)
            previous = None
            for segment in segments:
                start, end = parse(segment["start"]), parse(segment["end"])
                midnight = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time())
                if (start.date().isoformat() != day or not start < end <= midnight or
                        (previous is not None and start < previous) or segment["state"] not in STATE_LABELS):
                    raise ValueError("Invalid daily interval")
                if segment.get("cycle_id") and segment["cycle_id"] not in cycles:
                    raise ValueError("Daily interval refers to an unknown cycle")
                previous = end
        parse(payload["checkpoint"])
        if payload["state"] not in STATE_LABELS:
            raise ValueError("Invalid saved cycle state")
        if payload.get("current_cycle") and payload["current_cycle"] not in cycles:
            raise ValueError("Unknown active cycle")

    def __init__(self, payload=None, now=None, paused_mode=None):
        self.validate(payload)
        now = now or dt.datetime.now()
        self.days = copy.deepcopy(payload["days"]) if payload else {}
        self.cycles = copy.deepcopy(payload["cycles"]) if payload else {}
        self.current_cycle = payload.get("current_cycle") if payload else None
        self.last_update = now
        self.state = "stopped"
        if payload:
            self.last_update = parse(payload["checkpoint"])
            self.state = "offline" if payload.get("closed", False) else "unrecorded"
            self.advance(now)
        self.state = "work_paused" if paused_mode == "work" else "rest_paused" if paused_mode == "rest" else "stopped"

    def advance(self, now):
        if now <= self.last_update:
            return False
        start = self.last_update
        while start < now:
            midnight = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time())
            end = min(now, midnight)
            rows = self.days.setdefault(start.date().isoformat(), [])
            if (rows and rows[-1]["end"] == stamp(start) and rows[-1]["state"] == self.state
                    and rows[-1].get("cycle_id") == self.current_cycle):
                rows[-1]["end"] = stamp(end)
            else:
                rows.append({"start": stamp(start), "end": stamp(end), "state": self.state,
                             "cycle_id": self.current_cycle})
            start = end
        self.last_update = now
        return True

    def set_state(self, state, now):
        if state not in STATE_LABELS:
            raise ValueError("Unknown daily cycle state")
        self.advance(now)
        self.state = state

    def _new_cycle(self, phase, now):
        if self.current_cycle and self.cycles[self.current_cycle]["status"] == "open":
            self.cycles[self.current_cycle]["status"] = "incomplete"
        self.current_cycle = uuid.uuid4().hex
        self.cycles[self.current_cycle] = {"started_at": stamp(now), "phase": phase,
                                          "status": "open", "completed_at": None}

    def start_work(self, now, overtime=False):
        self.advance(now)
        current = self.cycles.get(self.current_cycle)
        if not current or current["phase"] != "work" or current["status"] != "open":
            self._new_cycle("work", now)
        self.state = "overtime" if overtime else "work"

    def start_rest(self, now, new_rest=False):
        self.advance(now)
        current = self.cycles.get(self.current_cycle)
        if not current or current["status"] != "open" or (new_rest and current["phase"] == "rest"):
            self._new_cycle("rest", now)
        self.cycles[self.current_cycle]["phase"] = "rest"
        self.state = "rest"

    def pause(self, mode, now):
        self.set_state("work_paused" if mode == "work" else "rest_paused" if mode == "rest" else "stopped", now)

    def finish_rest(self, now):
        self.advance(now)
        if self.current_cycle:
            current = self.cycles[self.current_cycle]
            has_work = any(segment.get("cycle_id") == self.current_cycle and segment["state"] in ("work", "overtime")
                           for segments in self.days.values() for segment in segments)
            current["status"] = "complete" if has_work else "partial"
            current["completed_at"] = stamp(now)
        self.current_cycle = None
        self.state = "stopped"

    def snapshot(self, closed=False):
        return {"version": 1, "days": self.days, "cycles": self.cycles,
                "current_cycle": self.current_cycle, "state": self.state,
                "checkpoint": stamp(self.last_update), "closed": closed}

    def summary(self, day):
        totals = {"work": 0, "overtime": 0, "rest": 0, "stopped": 0, "offline": 0, "unrecorded": 0}
        for segment in self.days.get(day, []):
            seconds = (parse(segment["end"]) - parse(segment["start"])).total_seconds()
            state = segment["state"]
            totals["stopped" if state in PAUSED_STATES else state] += seconds
            if state == "overtime":
                totals["work"] += seconds
        totals["complete_cycles"] = sum(cycle["status"] == "complete" and (cycle.get("completed_at") or "")[:10] == day
                                        for cycle in self.cycles.values())
        observed = totals["work"] + totals["rest"] + totals["stopped"]
        totals["work_percent"] = totals["work"] / observed * 100 if observed else 0
        return totals

    def cycle_rows(self, day):
        groups = {}
        for segment in self.days.get(day, []):
            identity = segment.get("cycle_id")
            if not identity:
                continue
            row = groups.setdefault(identity, {"id": identity, "start": segment["start"], "end": segment["end"],
                                               "work": 0, "rest": 0, "stopped": 0, "offline": 0, "unrecorded": 0})
            row["end"] = segment["end"]
            seconds = (parse(segment["end"]) - parse(segment["start"])).total_seconds()
            state = segment["state"]
            row["work" if state in ("work", "overtime") else "stopped" if state in PAUSED_STATES else state] += seconds
        for row in groups.values():
            row["status"] = self.cycles[row["id"]]["status"]
            row["started_at"] = self.cycles[row["id"]]["started_at"]
        return list(groups.values())


SUMMARY_HEADERS = ["تاریخ", "کار مجموع", "اضافه‌کاری", "استراحت", "توقف هر دو تایمر", "برنامه بسته", "ثبت‌نشده", "سیکل کامل", "درصد کار در زمان ثبت‌شده"]
TIMELINE_HEADERS = ["تاریخ", "شروع", "پایان", "وضعیت", "مدت", "شناسه سیکل", "وضعیت سیکل"]
CYCLE_HEADERS = ["تاریخ", "سیکل روز", "شروع", "پایان", "کار", "استراحت", "توقف", "برنامه بسته", "ثبت‌نشده", "وضعیت", "شناسه سیکل", "شروع اصلی سیکل"]


def append_cycle_sheets(workbook, log, day=None):
    from openpyxl.styles import Font, PatternFill
    days = [day] if day else sorted(log.days)
    summary_sheet = workbook.create_sheet("Daily Rhythm")
    cycle_sheet = workbook.create_sheet("Cycles")
    timeline_sheet = workbook.create_sheet("Timeline")
    summary_sheet.append(SUMMARY_HEADERS)
    cycle_sheet.append(CYCLE_HEADERS)
    timeline_sheet.append(TIMELINE_HEADERS)
    for date in days:
        values = log.summary(date)
        summary_sheet.append([dt.date.fromisoformat(date)] +
                             [values[key] / 86400 for key in ("work", "overtime", "rest", "stopped", "offline", "unrecorded")] +
                             [values["complete_cycles"], values["work_percent"] / 100])
        for number, row in enumerate(log.cycle_rows(date), 1):
            cycle_sheet.append([dt.date.fromisoformat(date), number, parse(row["start"]), parse(row["end"])] +
                               [row[key] / 86400 for key in ("work", "rest", "stopped", "offline", "unrecorded")] +
                               [STATUS_LABELS[row["status"]], row["id"], parse(row["started_at"])])
        for segment in log.days.get(date, []):
            meta = log.cycles.get(segment.get("cycle_id"), {})
            timeline_sheet.append([dt.date.fromisoformat(date), parse(segment["start"]), parse(segment["end"]),
                                   STATE_LABELS[segment["state"]],
                                   (parse(segment["end"]) - parse(segment["start"])).total_seconds() / 86400,
                                   segment.get("cycle_id") or "", STATUS_LABELS.get(meta.get("status"), "")])
    for sheet in (summary_sheet, cycle_sheet, timeline_sheet):
        sheet.sheet_view.rightToLeft = True
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="247D64")
        for column in range(1, sheet.max_column + 1):
            sheet.column_dimensions[sheet.cell(1, column).column_letter].width = 25
        for row in sheet.iter_rows(min_row=2):
            row[0].number_format = "yyyy-mm-dd"
            if sheet is summary_sheet:
                for cell in row[1:7]:
                    cell.number_format = "[h]:mm:ss"
                row[8].number_format = "0.0%"
            elif sheet is cycle_sheet:
                for cell in (row[2], row[3], row[11]):
                    cell.number_format = "yyyy-mm-dd hh:mm:ss"
                for cell in row[4:9]:
                    cell.number_format = "[h]:mm:ss"
            else:
                row[1].number_format = row[2].number_format = "yyyy-mm-dd hh:mm:ss"
                row[4].number_format = "[h]:mm:ss"


def export_cycles(filename, log, day=None):
    path = Path(filename)
    if path.suffix.lower() == ".csv":
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(TIMELINE_HEADERS)
            for date in ([day] if day else sorted(log.days)):
                for segment in log.days.get(date, []):
                    meta = log.cycles.get(segment.get("cycle_id"), {})
                    writer.writerow([date, segment["start"], segment["end"], STATE_LABELS[segment["state"]],
                                     duration_text((parse(segment["end"]) - parse(segment["start"])).total_seconds()),
                                     segment.get("cycle_id") or "", STATUS_LABELS.get(meta.get("status"), "")])
    else:
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.remove(workbook.active)
        append_cycle_sheets(workbook, log, day)
        workbook.save(path)
