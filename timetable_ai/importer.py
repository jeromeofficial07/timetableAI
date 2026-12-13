"""Excel import. All-or-nothing: if any row is invalid, NOTHING is saved and every
problem is reported with its sheet and row number so the user can fix the file once.

Sheets (all optional, processed in this order): Faculty, Sections, Rooms, Subjects.
Existing records are matched by name (subjects by code + section) and updated.
"""
import io
from collections import Counter

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from flask import current_app
from models import Allocation, Faculty, Room, Section, Subject, db

HEADERS = {
    "Faculty": ["Name", "Department", "Max per day", "Shift", "Short name", "Prefers", "Max in a row", "Day off"],
    "Sections": ["Name", "Strength", "Shift"],
    "Rooms": ["Name", "Capacity", "Type"],
    "Subjects": ["Code", "Name", "Section", "Faculty", "Type", "Hours per week", "Elective group", "Students",
                 "Lab periods", "Other teachers"],
}
SAMPLES = {
    "Faculty": [["Dr. Priya Sharma", "CSE", 4, "Both", "PS", "Early", 3, "Day F"]],
    "Sections": [["CSE-4A", 60, 1]],
    "Rooms": [["LH-301", 70, "Lecture"], ["Lab-C", 60, "Lab"]],
    "Subjects": [["CS401", "Compiler Design", "CSE-4A", "Dr. Priya Sharma", "Theory", 4],
                 ["CS4L1", "Compiler Lab", "CSE-4A", "Dr. Priya Sharma", "Lab", 2]],
}
OPTIONAL_TAIL = {"Sections": 1, "Faculty": 5, "Subjects": 4}      # old shorter sheets still import
MAX_ERRORS = 40


# --------------------------------------------------------------- template ----
def make_template() -> bytes:
    wb = Workbook()
    info = wb.active
    info.title = "Read me"
    for line in [
        "Timetable AI - import template",
        "",
        "1. Fill the sheets Faculty, Sections, Rooms, Subjects (any can be left empty).",
        "2. DELETE the grey sample rows before uploading.",
        "3. Type must be Lecture/Lab for rooms and Theory/Lab for subjects.",
        "4. Lab hours must be a multiple of the lab block (2 or 3 periods; set 'Lab periods').",
        "5. Subjects must refer to a Section and Faculty name that exist (in this file or already in the app).",
        "6. Existing records with the same name are updated, not duplicated.",
    ]:
        info.append([line])
    info["A1"].font = Font(bold=True, size=14, color="B3261E")
    info.column_dimensions["A"].width = 100

    head_fill = PatternFill("solid", fgColor="B3261E")
    for sheet, cols in HEADERS.items():
        ws = wb.create_sheet(sheet)
        ws.append(cols)
        for c in ws[1]:
            c.font, c.fill = Font(bold=True, color="FFFFFF"), head_fill
        for row in SAMPLES[sheet]:
            ws.append(row)
        for row_cells in ws.iter_rows(min_row=2):
            for cell in row_cells:
                cell.font = Font(italic=True, color="888888")
        for i in range(len(cols)):
            ws.column_dimensions[chr(65 + i)].width = 24
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------- parsing ----
def _text(v, name):
    s = "" if v is None else str(v).strip()
    if not s:
        raise ValueError(f"{name} is required")
    return s


def _int(v, name, lo, hi):
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if n != int(n) or not lo <= n <= hi:
        raise ValueError(f"{name} must be a whole number between {lo} and {hi}")
    return int(n)


def _choice(v, name, options):
    s = _text(v, name).lower()
    if s not in options:
        raise ValueError(f"{name} must be one of: {', '.join(o.title() for o in options)}")
    return s


def _by_name(model, name):
    return model.query.filter(func.lower(model.name) == name.lower()).first()


def _fac_shift(value):
    """Blank / 'both' -> None (teaches both shifts); 1 or 2 -> 0-based shift index."""
    if value is None or str(value).strip().lower() in ("", "both"):
        return None
    return _int(value, "Shift", 1, current_app.config["TT"].N_SHIFTS) - 1


def _wishes(r):
    """Optional teacher columns: Short name, Prefers (Early/Late), Max in a row, Day off (a day name)."""
    cfg = current_app.config["TT"]
    prefer = str(r[5]).strip().lower() if r[5] not in (None, "") else ""
    if prefer not in ("", "early", "late", "none", "no preference"):
        raise ValueError("Prefers must be Early, Late or blank")
    off = None
    if r[7] not in (None, ""):
        names = [d.strip().lower() for d in cfg.DAYS]
        want = str(r[7]).strip().lower()
        if want not in names:
            raise ValueError(f"Day off must be one of: {', '.join(cfg.DAYS)}")
        off = names.index(want)
    out = {"short": str(r[4]).strip()[:12] if r[4] not in (None, "") else None,
           "prefer": prefer if prefer in ("early", "late") else None,
           "max_run": _int(r[6], "Max in a row", 1, cfg.PER_SHIFT) if r[6] not in (None, "") else None,
           "day_off": off}
    # a blank cell leaves the saved value alone, so an old 4-column sheet never wipes preferences
    out = {k: v for k, v in out.items() if v is not None}
    if prefer in ("none", "no preference"):
        out["prefer"] = None
    return out


def _rows(ws, sheet, errors):
    it = ws.iter_rows(values_only=True)
    header = next(it, None)
    need = HEADERS[sheet][:len(HEADERS[sheet]) - OPTIONAL_TAIL.get(sheet, 0)]
    got = [str(h).strip().lower() if h else "" for h in (header or [])][:len(need)]
    if got != [h.lower() for h in need]:
        errors.append(f"{sheet}: first row must be exactly: {', '.join(HEADERS[sheet])}")
        return
    for i, row in enumerate(it, start=2):
        if row and any(c not in (None, "") for c in row):
            yield i, list(row) + [None] * (len(HEADERS[sheet]) - len(row))


# ------------------------------------------------------------------ import ----
def import_workbook(stream):
    """Returns (counts, errors). counts is a Counter like {'Faculty created': 2, ...}."""
    counts, errors = Counter(), []
    try:
        wb = load_workbook(stream, read_only=True, data_only=True)
    except Exception:
        return counts, ["That file is not a valid .xlsx workbook."]

    sheets = {n.lower(): wb[n] for n in wb.sheetnames}
    if not any(s.lower() in sheets for s in HEADERS):
        return counts, ["No Faculty / Sections / Rooms / Subjects sheet found. Use the template."]

    def put(sheet, i, fn):
        try:
            fn()
        except ValueError as e:
            errors.append(f"{sheet} row {i}: {e}")

    def upsert(model, name, **values):
        obj = _by_name(model, name)
        counts[f"{model.__name__} {'updated' if obj else 'created'}"] += 1
        if not obj:
            obj = model(name=name)
            db.session.add(obj)
        for k, v in values.items():
            setattr(obj, k, v)
        db.session.flush()
        return obj

    if "faculty" in sheets:
        for i, r in _rows(sheets["faculty"], "Faculty", errors):
            put("Faculty", i, lambda: upsert(
                Faculty, _text(r[0], "Name"),
                department=str(r[1]).strip() if r[1] else "General",
                max_per_day=_int(r[2] if r[2] is not None else 4, "Max per day", 1, 8),
                shift=_fac_shift(r[3]), **_wishes(r)))

    if "sections" in sheets:
        for i, r in _rows(sheets["sections"], "Sections", errors):
            put("Sections", i, lambda: upsert(
                Section, _text(r[0], "Name"), strength=_int(r[1], "Strength", 1, 500),
                shift=_int(r[2] if r[2] is not None else 1, "Shift", 1,
                           current_app.config["TT"].N_SHIFTS) - 1))

    if "rooms" in sheets:
        for i, r in _rows(sheets["rooms"], "Rooms", errors):
            put("Rooms", i, lambda: upsert(
                Room, _text(r[0], "Name"), capacity=_int(r[1], "Capacity", 1, 1000),
                kind=_choice(r[2], "Type", ("lecture", "lab"))))

    if "subjects" in sheets:
        for i, r in _rows(sheets["subjects"], "Subjects", errors):
            def add_subject(r=r):
                code, name = _text(r[0], "Code"), _text(r[1], "Name")
                sec = _by_name(Section, _text(r[2], "Section"))
                fac = _by_name(Faculty, _text(r[3], "Faculty"))
                if not sec:
                    raise ValueError(f"section '{r[2]}' does not exist")
                if not fac:
                    raise ValueError(f"faculty '{r[3]}' does not exist")
                kind = _choice(r[4], "Type", ("theory", "lab"))
                hours = _int(r[5], "Hours per week", 1, 20)
                lab_len = _int(r[8], "Lab periods", 2, 3) if (kind == "lab" and r[8] not in (None, "")) else \
                    (2 if kind == "lab" else None)
                if kind == "lab" and hours % lab_len:
                    raise ValueError(f"lab hours must be a multiple of {lab_len}")
                co = []
                for nm in str(r[9] or "").replace(",", ";").split(";"):
                    if nm.strip():
                        f = _by_name(Faculty, nm.strip())
                        if not f:
                            raise ValueError(f"other teacher '{nm.strip()}' does not exist")
                        co.append(f)
                subj = Subject.query.filter_by(section_id=sec.id).filter(
                    func.lower(Subject.code) == code.lower()).first()
                counts[f"Subject {'updated' if subj else 'created'}"] += 1
                if subj:
                    Allocation.query.filter_by(subject_id=subj.id).delete()  # old schedule is stale
                else:
                    subj = Subject(code=code, section_id=sec.id)
                    db.session.add(subj)
                subj.name, subj.kind, subj.hours_per_week, subj.faculty_id = name, kind, hours, fac.id
                subj.elective = (str(r[6]).strip()[:40] or None) if r[6] not in (None, "") else None
                subj.students = _int(r[7], "Students", 1, 500) if r[7] not in (None, "") else None
                subj.lab_periods = lab_len
                subj.co_faculty = [f for f in co if f.id != fac.id]
                db.session.flush()
            put("Subjects", i, add_subject)

    wb.close()
    if errors:
        db.session.rollback()
        return Counter(), errors[:MAX_ERRORS]
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return Counter(), ["The database rejected the data (duplicate names inside the file?)."]
    return counts, []