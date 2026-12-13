"""HTTP layer. Thin: validate input, call services, render."""
import csv
import hmac
import io
from datetime import datetime

from flask import (Blueprint, jsonify, Response, abort, current_app, flash, redirect, render_template,
                   request, session, url_for)
from sqlalchemy.exc import IntegrityError

import assistant
import exports
import importer
import services
import versions as vers
from models import (Allocation, Faculty, RunLog, Room, Section, Snapshot, Subject, Unavailability, db)

bp = Blueprint("main", __name__)


# ------------------------------------------------------------------ auth ----
@bp.before_request
def require_login():
    if request.endpoint in ("main.login", "main.landing", "static") or session.get("user"):
        return None
    return redirect(url_for("main.login", next=request.path))


@bp.route("/login", methods=["GET", "POST"])
def login():
    cfg = current_app.config
    if request.method == "POST":
        ok_user = hmac.compare_digest(request.form.get("username", ""), cfg["ADMIN_USERNAME"])
        ok_pass = hmac.compare_digest(request.form.get("password", ""), cfg["ADMIN_PASSWORD"])
        if ok_user and ok_pass:
            session["user"] = cfg["ADMIN_USERNAME"]
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//")
                            else url_for("main.dashboard"))
        flash("Invalid credentials.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("main.login"))


# ---------------------------------------------------------------- landing ----
@bp.route("/")
def landing():
    return render_template("landing.html")


# ------------------------------------------------------------- dashboard ----
@bp.route("/dashboard")
def dashboard():
    cfg = current_app.config["TT"]
    stats = {
        "Faculty": Faculty.query.count(), "Sections": Section.query.count(),
        "Subjects": Subject.query.count(), "Rooms": Room.query.count(),
        "Sessions": Allocation.query.count(),
    }
    checklist = [
        ("Add your faculty", stats["Faculty"] > 0, "main.faculty"),
        ("Add sections (class groups)", stats["Sections"] > 0, "main.sections"),
        ("Add lecture rooms and labs", stats["Rooms"] > 0, "main.rooms"),
        ("Add subjects (who teaches what)", stats["Subjects"] > 0, "main.subjects"),
        ("Generate your first timetable", stats["Sessions"] > 0, "main.dashboard"),
    ]
    return render_template(
        "dashboard.html", stats=stats, issues=services.diagnose(cfg), checklist=checklist,
        last=RunLog.query.order_by(RunLog.id.desc()).first(),
        runs=RunLog.query.order_by(RunLog.id.desc()).limit(5).all(),
    )


# ------------------------------------------------------------ master data ----
def _int(name, lo=1, hi=1000):
    raw = (request.form.get(name) or "").strip()
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name.replace('_id', '').replace('_', ' ')} is required (pick or type a number)")
    if not lo <= value <= hi:
        raise ValueError(f"{name.replace('_', ' ')} must be between {lo} and {hi}")
    return value


def _shift_or_both():
    """Form value 'both' (or empty) -> None, otherwise a valid 0-based shift index."""
    raw = request.form.get("shift", "both")
    if raw in ("", "both"):
        return None
    return _int("shift", 0, current_app.config["TT"].N_SHIFTS - 1)


def _wishes():
    """Teacher preferences from the form: short name, early/late wish, max in a row, preferred day off."""
    prefer = request.form.get("prefer", "")
    if prefer not in ("", "both", "early", "late"):
        raise ValueError("preference must be early or late")
    raw_run = (request.form.get("max_run") or "").strip()
    raw_off = request.form.get("day_off", "both")
    return {
        "short": (request.form.get("short") or "").strip()[:12] or None,
        "prefer": prefer if prefer in ("early", "late") else None,
        "max_run": _int("max_run", 1, _tt().PER_SHIFT) if raw_run else None,
        "day_off": None if raw_off in ("", "both") else _int("day_off", 0, len(_tt().DAYS) - 1),
    }


def _commit(success_msg):
    try:
        db.session.commit()
        flash(success_msg, "ok")
        return True
    except IntegrityError:
        db.session.rollback()
        flash("That entry already exists or is still in use.", "error")
        return False


def _delete(model, pk, label):
    obj = db.get_or_404(model, pk)
    if isinstance(obj, (Faculty, Section)) and obj.subjects:
        flash(f"Remove {label}'s subjects first.", "error")
    else:
        db.session.delete(obj)
        _commit(f"{label} removed.")


@bp.route("/faculty", methods=["GET", "POST"])
def faculty():
    if request.method == "POST":
        try:
            db.session.add(Faculty(name=request.form["name"].strip(),
                                   department=request.form["department"].strip() or "General",
                                   max_per_day=_int("max_per_day", 1, 8),
                                   shift=_shift_or_both(), **_wishes()))
            _commit("Faculty added.")
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "error")
        return redirect(url_for("main.faculty"))
    return render_template("faculty.html", items=Faculty.query.order_by(Faculty.name).all())


@bp.post("/faculty/<int:pk>/delete")
def faculty_delete(pk):
    _delete(Faculty, pk, "Faculty member")
    return redirect(url_for("main.faculty"))


@bp.route("/rooms", methods=["GET", "POST"])
def rooms():
    if request.method == "POST":
        try:
            kind = request.form["kind"]
            if kind not in ("lecture", "lab"):
                raise ValueError("kind")
            db.session.add(Room(name=request.form["name"].strip(), kind=kind,
                                capacity=_int("capacity", 1, 1000)))
            _commit("Room added.")
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "error")
        return redirect(url_for("main.rooms"))
    return render_template("rooms.html", items=Room.query.order_by(Room.name).all())


@bp.post("/rooms/<int:pk>/delete")
def rooms_delete(pk):
    _delete(Room, pk, "Room")
    return redirect(url_for("main.rooms"))


@bp.route("/sections", methods=["GET", "POST"])
def sections():
    tt = current_app.config["TT"]
    if request.method == "POST":
        try:
            dept = request.form.get("department", "").strip().upper().replace(" ", "") or "CSE"
            year = _int("year", 1, 6)
            letters = [x.strip().upper() for x in request.form.get("letters", "A").replace(";", ",").split(",")
                       if x.strip()]
            if not letters:
                raise ValueError("enter at least one section letter, e.g. A or A, B")
            strength = _int("strength", 1, 500)
            shift = _int("shift", 0, tt.N_SHIFTS - 1)
            made = []
            for letter in letters:
                name = f"{dept}-{year}{letter}"
                if Section.query.filter_by(name=name).first():
                    flash(f"{name} already exists.", "error")
                    continue
                db.session.add(Section(name=name, strength=strength, shift=shift))
                made.append(name)
            if made:
                _commit("Added: " + ", ".join(made) + ".")
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "error")
        return redirect(url_for("main.sections"))
    return render_template("sections.html", items=Section.query.order_by(Section.name).all())


@bp.post("/sections/<int:pk>/delete")
def sections_delete(pk):
    _delete(Section, pk, "Section")
    return redirect(url_for("main.sections"))


@bp.route("/subjects", methods=["GET", "POST"])
def subjects():
    if request.method == "POST":
        try:
            kind = request.form.get("kind", "")
            if kind not in ("theory", "lab"):
                raise ValueError("choose Theory or Lab")
            hours = _int("hours_per_week", 1, 20)
            lab_len = _lab_periods(kind, hours)
            sec = db.session.get(Section, _int("section_id", 1, 10**9))
            fac = db.session.get(Faculty, _int("faculty_id", 1, 10**9))
            if not sec or not fac:
                raise ValueError("choose a section and a faculty member")
            _check_shift_match(sec, fac)
            db.session.add(Subject(
                code=request.form["code"].strip(), name=request.form["name"].strip(),
                kind=kind, hours_per_week=hours, section_id=sec.id, faculty_id=fac.id,
                elective=_elective(), students=_students(), lab_periods=lab_len,
                co_faculty=_co_faculty(sec, fac)))
            _commit("Subject added.")
        except (ValueError, KeyError) as e:
            flash(f"Invalid input: {e}", "error")
        return redirect(url_for("main.subjects"))
    return render_template(
        "subjects.html",
        items=Subject.query.join(Section).order_by(Section.name, Subject.code).all(),
        sections=Section.query.order_by(Section.name).all(),
        faculty=Faculty.query.order_by(Faculty.name).all(),
    )


@bp.post("/subjects/<int:pk>/delete")
def subjects_delete(pk):
    _delete(Subject, pk, "Subject")
    return redirect(url_for("main.subjects"))


# ------------------------------------------------------------ constraints ----
@bp.route("/constraints")
def constraints():
    return render_template(
        "constraints.html",
        faculty=Faculty.query.order_by(Faculty.name).all(),
        blocks=Unavailability.query.join(Faculty).order_by(Faculty.name, Unavailability.day,
                                                          Unavailability.period).all(),
    )


def _add_blocks(faculty_id, days, periods):
    existing = {(u.day, u.period) for u in Unavailability.query.filter_by(faculty_id=faculty_id)}
    added = 0
    for d in days:
        for p in periods:
            if (d, p) not in existing:
                db.session.add(Unavailability(faculty_id=faculty_id, day=d, period=p))
                added += 1
    db.session.commit()
    return added


@bp.post("/constraints/ai")
def constraints_ai():
    tt = current_app.config["TT"]
    people = [(f.id, f.name) for f in Faculty.query.all()]
    try:
        prop = assistant.interpret(request.form.get("text", ""), people, tt)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("main.constraints"))
    n = _add_blocks(prop.faculty_id, prop.days, prop.periods)
    who = db.session.get(Faculty, prop.faculty_id).name
    flash(f"{who}: blocked {n} slot(s) across "
          f"{', '.join(tt.DAYS[d] for d in prop.days)} (parsed by {prop.source}).", "ok")
    return redirect(url_for("main.constraints"))


@bp.post("/constraints/manual")
def constraints_manual():
    tt = current_app.config["TT"]
    try:
        fid = _int("faculty_id", 1, 10**9)
        day = _int("day", 0, len(tt.DAYS) - 1)
        a, b = _int("from_period", 1, tt.PER_SHIFT), _int("to_period", 1, tt.PER_SHIFT)
        shift = request.form.get("shift", "all")
        shifts = range(tt.N_SHIFTS) if shift == "all" else [_int("shift", 0, tt.N_SHIFTS - 1)]
        local = range(min(a, b) - 1, max(a, b))
        n = _add_blocks(fid, [day], [sh * tt.PER_SHIFT + p for sh in shifts for p in local])
        flash(f"Blocked {n} slot(s).", "ok")
    except (ValueError, KeyError) as e:
        flash(f"Invalid input: {e}", "error")
    return redirect(url_for("main.constraints"))


@bp.post("/constraints/<int:pk>/delete")
def constraints_delete(pk):
    db.session.delete(db.get_or_404(Unavailability, pk))
    db.session.commit()
    return redirect(url_for("main.constraints"))


# --------------------------------------------------------------- generate ----
@bp.post("/generate")
def generate():
    tt = current_app.config["TT"]
    errors = [m for lvl, m in services.diagnose(tt) if lvl == "error"]
    if errors:
        flash("Fix these before generating: " + " | ".join(errors[:3]), "error")
        return redirect(url_for("main.dashboard"))
    vers.save(f"Before regenerate · {datetime.now():%d %b %H:%M}", auto=True)   # so old vs new can be compared
    result = services.build_and_solve(tt)
    if result.ok:
        flash(f"Timetable generated ({result.status}, {result.seconds:.1f}s, "
              f"{len(result.sessions)} sessions).", "ok")
        return redirect(url_for("main.timetable"))
    flash(f"Could not generate a conflict-free timetable ({result.status}). "
          "Your previous timetable was kept. Here is why:", "error")
    for line in services.explain_failure(tt):
        flash(line, "error")
    return redirect(url_for("main.dashboard"))


# -------------------------------------------------------------- timetable ----
def _entities(view):
    model = {"section": Section, "faculty": Faculty, "room": Room}[view]
    return model.query.order_by(model.name).all()


@bp.route("/timetable")
def timetable():
    tt = current_app.config["TT"]
    view = request.args.get("view", "section")
    if view not in ("section", "faculty", "room"):
        view = "section"
    entities = _entities(view)
    selected = request.args.get("id", type=int) or (entities[0].id if entities else None)
    rows = services.grid_for(view, selected, tt) if selected else {}
    entity = next((e for e in entities if e.id == selected), None)
    columns, groups = services.columns_for(view, entity, tt)
    return render_template("timetable.html", view=view, entities=entities, selected=selected,
                           rows=rows, columns=columns, groups=groups,
                           empty=Allocation.query.count() == 0)


@bp.route("/timetable/export.csv")
def export_csv():
    tt = current_app.config["TT"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Section", "Shift", "Day", "From period", "To period", "Time", "Code", "Subject",
                "Type", "Faculty", "Room"])
    for a in Allocation.query.join(Subject).join(Section).order_by(Section.name, Allocation.day,
                                                                   Allocation.start):
        s, end = a.subject, a.start + a.length - 1
        first, last = a.start % tt.PER_SHIFT + 1, end % tt.PER_SHIFT + 1
        w.writerow([s.section.name, tt.SHIFT_NAMES[a.start // tt.PER_SHIFT], tt.DAYS[a.day], first, last,
                    tt.PERIOD_TIMES[a.start].split("-")[0] + "-" + tt.PERIOD_TIMES[end].split("-")[1],
                    s.code, s.name, s.kind, s.faculty.name, a.room.name])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=timetable.csv"})


# ---------------------------------------------------------------- editing ----
EDITABLE = {"faculty": Faculty, "rooms": Room, "sections": Section, "subjects": Subject}


def _tt():
    return current_app.config["TT"]


def _elective():
    return (request.form.get("elective") or "").strip()[:40] or None


def _students():
    raw = (request.form.get("students") or "").strip()
    if not raw:
        return None
    return _int("students", 1, 500)


def _lab_periods(kind, hours):
    """Length of one lab block (2 or 3 periods); None for theory. Checks hours fit whole blocks."""
    if kind != "lab":
        return None
    n = _int("lab_periods", 2, 3) if (request.form.get("lab_periods") or "").strip() else 2
    if hours % n:
        raise ValueError(f"lab hours must be a multiple of {n} (one lab block = {n} periods)")
    return n


def _co_faculty(section, lead):
    """Other teachers who are in the room with the lead teacher (lab batches, team teaching)."""
    ids = {int(x) for x in request.form.getlist("co_faculty") if x.strip().isdigit()}
    ids.discard(lead.id)
    people = Faculty.query.filter(Faculty.id.in_(ids)).all() if ids else []
    for f in people:
        _check_shift_match(section, f)
    return people


def _check_shift_match(section, faculty):
    if faculty.shift is not None and faculty.shift != (section.shift or 0):
        names = _tt().SHIFT_NAMES
        raise ValueError(f"{faculty.name} works in the {names[faculty.shift]} but {section.name} studies "
                         f"in the {names[section.shift or 0]}. Pick a teacher from that shift.")


def _edit_fields(entity):
    """(key, label, input type, options) for the generic edit form."""
    if entity == "faculty":
        return [("name", "Name", "text", None), ("department", "Department", "text", None),
                ("max_per_day", "Max periods / day", "number", None),
                ("shift", "Shift", "select",
                 [("both", "Both shifts")] + list(enumerate(current_app.config["TT"].SHIFT_NAMES))),
                ("short", "Short name printed on timetables (optional)", "text", None),
                ("prefer", "Prefers (optional wish)", "select",
                 [("both", "No preference"), ("early", "Early periods of the shift"),
                  ("late", "Late periods of the shift")]),
                ("max_run", "Most periods in a row (optional rule)", "number", None),
                ("day_off", "Preferred free day (optional wish)", "select",
                 [("both", "No preferred day")] + list(enumerate(_tt().DAYS)))]
    if entity == "rooms":
        return [("name", "Room", "text", None), ("capacity", "Capacity", "number", None),
                ("kind", "Type", "select", [("lecture", "Lecture hall"), ("lab", "Laboratory")])]
    if entity == "sections":
        return [("name", "Section", "text", None), ("strength", "Strength", "number", None),
                ("shift", "Shift", "select",
                 [(i, n) for i, n in enumerate(current_app.config["TT"].SHIFT_NAMES)])]
    return [("code", "Code", "text", None), ("name", "Name", "text", None),
            ("section_id", "Section", "select",
             [(s.id, f"{s.name} ({_tt().SHIFT_NAMES[s.shift or 0]})") for s in Section.query.order_by(Section.name)]),
            ("faculty_id", "Faculty", "select",
             [(f.id, f"{f.name} ({_tt().SHIFT_NAMES[f.shift] if f.shift is not None else 'Both shifts'})")
              for f in Faculty.query.order_by(Faculty.name)]),
            ("kind", "Type", "select", [("theory", "Theory"), ("lab", "Lab")]),
            ("hours_per_week", "Hours / week", "number", None),
            ("lab_periods", "Lab block length (labs only)", "select", [(2, "2 periods"), (3, "3 periods")]),
            ("co_faculty", "Other teachers in the room (optional)", "multi",
             [(f.id, f.name) for f in Faculty.query.order_by(Faculty.name)]),
            ("elective", "Elective group (optional)", "text", None),
            ("students", "Students in this subject (optional)", "number", None)]


def _name(field="name"):
    value = request.form.get(field, "").strip()
    if not value:
        raise ValueError(f"{field} is required")
    return value


def _apply_edit(entity, obj):
    if entity == "faculty":
        obj.name, obj.max_per_day = _name(), _int("max_per_day", 1, 8)
        obj.department = request.form.get("department", "").strip() or "General"
        new_shift = _shift_or_both()
        if new_shift is not None and new_shift != obj.shift:
            for sub in obj.subjects:               # classes this teacher can no longer take
                if (sub.section.shift or 0) != new_shift:
                    raise ValueError(f"{obj.name} still teaches {sub.code} to {sub.section.name} "
                                     f"({_tt().SHIFT_NAMES[sub.section.shift or 0]}). Remove or "
                                     f"reassign that subject first.")
        obj.shift = new_shift
        for key, value in _wishes().items():
            setattr(obj, key, value)
    elif entity == "rooms":
        kind = request.form.get("kind")
        if kind not in ("lecture", "lab"):
            raise ValueError("invalid room type")
        obj.name, obj.kind, obj.capacity = _name(), kind, _int("capacity", 1, 1000)
    elif entity == "sections":
        obj.name, obj.strength = _name(), _int("strength", 1, 500)
        new_shift = _int("shift", 0, current_app.config["TT"].N_SHIFTS - 1)
        if new_shift != (obj.shift or 0):
            for sub in obj.subjects:
                if sub.faculty.shift is not None and sub.faculty.shift != new_shift:
                    raise ValueError(f"{sub.faculty.name} ({sub.code}) works in the "
                                     f"{_tt().SHIFT_NAMES[sub.faculty.shift]}. Reassign that subject "
                                     f"to a teacher in the {_tt().SHIFT_NAMES[new_shift]} first.")
            Allocation.query.filter(Allocation.subject_id.in_(
                [s.id for s in obj.subjects])).delete(synchronize_session=False)
            flash("Shift changed: this section's timetable was cleared - generate again.", "ok")
        obj.shift = new_shift
    else:
        kind = request.form.get("kind")
        if kind not in ("theory", "lab"):
            raise ValueError("invalid subject type")
        hours = _int("hours_per_week", 1, 20)
        lab_len = _lab_periods(kind, hours)
        section, faculty = (db.session.get(Section, _int("section_id", 1, 10**9)),
                            db.session.get(Faculty, _int("faculty_id", 1, 10**9)))
        if not section or not faculty:
            raise ValueError("unknown section or faculty")
        _check_shift_match(section, faculty)
        obj.code, obj.name, obj.kind, obj.hours_per_week = _name("code"), _name(), kind, hours
        obj.section_id, obj.faculty_id = section.id, faculty.id
        obj.elective, obj.students = _elective(), _students()
        obj.lab_periods, obj.co_faculty = lab_len, _co_faculty(section, faculty)
        Allocation.query.filter_by(subject_id=obj.id).delete()   # old sessions are now stale


@bp.route("/edit/<entity>/<int:pk>", methods=["GET", "POST"])
def edit(entity, pk):
    if entity not in EDITABLE:
        abort(404)
    obj = db.get_or_404(EDITABLE[entity], pk)
    if request.method == "POST":
        try:
            _apply_edit(entity, obj)
            if _commit("Changes saved. Regenerate the timetable to apply them."):
                return redirect(url_for(f"main.{entity}"))
        except (ValueError, KeyError) as e:
            db.session.rollback()
            flash(f"Invalid input: {e}", "error")
        return redirect(url_for("main.edit", entity=entity, pk=pk))
    return render_template("edit.html", entity=entity, obj=obj, fields=_edit_fields(entity))


# --------------------------------------------------------------- versions ----
@bp.route("/versions", methods=["GET", "POST"])
def versions():
    tt = current_app.config["TT"]
    if request.method == "POST":
        snap = vers.save(request.form.get("name", ""))
        flash(f"Saved “{snap.name}”." if snap else "Generate a timetable first, then save it.",
              "ok" if snap else "error")
        return redirect(url_for("main.versions"))
    a, b = request.args.get("a", ""), request.args.get("b", "")
    diff = vers.compare(a, b, tt) if a and b else None
    if a and b and diff is None:
        flash("One of those versions no longer exists.", "error")
    return render_template("versions.html", items=Snapshot.query.order_by(Snapshot.id.desc()).all(),
                           a=a, b=b, diff=diff, live=Allocation.query.count())


@bp.post("/versions/<int:pk>/restore")
def versions_restore(pk):
    snap = db.get_or_404(Snapshot, pk)
    vers.save(f"Before restoring “{snap.name}”", auto=True)
    done, skipped, bad = vers.restore(pk)
    msg = f"Restored “{snap.name}”: {done} classes."
    if skipped:
        msg += f" {skipped} skipped (their subject or room no longer exists)."
    if bad:
        msg += f" {bad} subject(s) no longer match their weekly hours - regenerate if the data changed."
    flash(msg, "ok" if not (skipped or bad) else "error")
    return redirect(url_for("main.timetable"))


@bp.post("/versions/<int:pk>/delete")
def versions_delete(pk):
    db.session.delete(db.get_or_404(Snapshot, pk))
    db.session.commit()
    flash("Version deleted.", "ok")
    return redirect(url_for("main.versions"))


# ----------------------------------------------------------------- import ----
@bp.route("/import", methods=["GET", "POST"])
def import_page():
    counts, errors = None, []
    if request.method == "POST":
        f = request.files.get("file")
        if not f or not f.filename.lower().endswith(".xlsx"):
            errors = ["Choose an .xlsx file (use the template)."]
        else:
            counts, errors = importer.import_workbook(f.stream)
            if not errors:
                flash("Import complete. Regenerate the timetable to use the new data.", "ok")
    return render_template("import.html", counts=counts, errors=errors)


@bp.route("/import/template.xlsx")
def import_template():
    return Response(importer.make_template(),
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=timetable_template.xlsx"})


# ------------------------------------------------------------ substitutes ----
@bp.route("/substitute")
def substitute():
    tt = current_app.config["TT"]
    people = Faculty.query.order_by(Faculty.name).all()
    fid, day = request.args.get("faculty_id", type=int), request.args.get("day", type=int)
    absent = plan = None
    if fid and day is not None and 0 <= day < len(tt.DAYS) and db.session.get(Faculty, fid):
        absent, plan = services.find_substitutes(fid, day, tt)
    return render_template("substitute.html", people=people, fid=fid, day=day, absent=absent,
                           plan=plan, no_timetable=Allocation.query.count() == 0)


@bp.route("/timetable/export.pdf")
def export_pdf():
    """?view=section&id=3 -> one page; ?view=section&all=1 -> one page per section."""
    view = request.args.get("view", "section")
    if view not in ("section", "faculty", "room"):
        abort(404)
    if request.args.get("all"):
        ids = [e.id for e in _entities(view)]
    else:
        ids = [request.args.get("id", type=int)]
    if not ids or ids == [None] or Allocation.query.count() == 0:
        flash("Generate a timetable first.", "error")
        return redirect(url_for("main.timetable"))
    pdf = exports.build_pdf(current_app.config["TT"], current_app.config["COLLEGE_NAME"], view, ids)
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=timetable_{view}.pdf"})


@bp.route("/timetable/printout.pdf")
def export_printout():
    """The college's own printed format. ?id=3 -> one section; ?all=1 -> every section."""
    ids = [e.id for e in _entities("section")] if request.args.get("all") else [request.args.get("id", type=int)]
    if not ids or ids == [None] or Allocation.query.count() == 0:
        flash("Generate a timetable first.", "error")
        return redirect(url_for("main.timetable"))
    pdf = exports.build_printout(current_app.config["TT"], current_app.config["COLLEGE_NAME"],
                                 current_app.config["DEPARTMENT"], ids)
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": "inline; filename=timetable_printout.pdf"})


# ------------------------------------------------------- drag-and-drop edit ----
@bp.get("/timetable/targets/<int:alloc_id>")
def move_targets(alloc_id):
    a = db.get_or_404(Allocation, alloc_id)
    return jsonify(targets=services.valid_targets(a, current_app.config["TT"]))


@bp.post("/timetable/move")
def move_session():
    data = request.get_json(silent=True) or {}
    try:
        alloc_id, day, start = int(data["alloc_id"]), int(data["day"]), int(data["start"])
    except (KeyError, TypeError, ValueError):
        return jsonify(ok=False, message="Bad request."), 400
    ok, message = services.apply_move(alloc_id, day, start, current_app.config["TT"])
    if ok:
        flash(message, "ok")
    return jsonify(ok=ok, message=message), (200 if ok else 409)