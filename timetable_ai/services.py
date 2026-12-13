"""Glue between the database and the pure solver, plus pre-flight diagnostics."""
from collections import defaultdict

import scheduler
from models import (Allocation, Faculty, RunLog, Room, Section, Subject, db)


def shift_window(cfg, section):
    """(first period, end period) of the shift this section studies in."""
    lo = min(max(section.shift or 0, 0), cfg.N_SHIFTS - 1) * cfg.PER_SHIFT
    return lo, lo + cfg.PER_SHIFT


def when(cfg, start, length=1):
    """'1st Shift · P2' or '2nd Shift · P4-P5' for display."""
    sh, local = divmod(start, cfg.PER_SHIFT)
    last = local + length
    return f"{cfg.SHIFT_NAMES[sh]} · P{local + 1}" + (f"–P{last}" if length > 1 else "")


def columns_for(view, entity, cfg):
    """Columns to draw for a timetable view -> (columns, groups).
    A section only shows its own shift; faculty and room views show every shift side by side.
    columns: {'p': period index, or None for a gap, 'label', 'time'}; groups: [(shift name, n_cols)]."""
    shifts = [min(getattr(entity, "shift", 0) or 0, cfg.N_SHIFTS - 1)] if view == "section" \
        else list(range(cfg.N_SHIFTS))
    columns, groups = [], []
    for i, sh in enumerate(shifts):
        if i:
            columns.append({"p": None}); groups.append(("", 1))
        begin = len(columns)
        for local in range(cfg.PER_SHIFT):
            p = sh * cfg.PER_SHIFT + local
            columns.append({"p": p, "label": f"P{local + 1}", "time": cfg.PERIOD_TIMES[p]})
            if (local + 1) in cfg.BREAKS_AFTER and local + 1 < cfg.PER_SHIFT:
                columns.append({"p": None})
        groups.append((cfg.SHIFT_NAMES[sh], len(columns) - begin))
    return columns, groups


def _inputs(cfg, ignore=frozenset(), prefs=True):
    """Plain solver inputs from the DB. `ignore` = faculty ids whose blocked slots are
    dropped (the string 'all' drops everyone's). `prefs=False` drops the teacher preferences
    (used for relaxation probing)."""
    subjects = [
        scheduler.SubjectIn(s.id, s.kind, s.hours_per_week, s.section_id, s.faculty_id,
                            s.students or s.section.strength, *shift_window(cfg, s.section),
                            group=(s.section_id, s.elective.strip().lower()) if (s.elective or "").strip() else None,
                            length=s.length, extra=tuple(f.id for f in s.teachers[1:]))
        for s in Subject.query.all()
    ]
    rooms = [scheduler.RoomIn(r.id, r.kind, r.capacity) for r in Room.query.all()]
    faculty = []
    for f in Faculty.query.all():
        blocked = set() if ignore == "all" or f.id in ignore else {(u.day, u.period) for u in f.unavailable}
        blocked |= {(d, p) for d in range(len(cfg.DAYS)) for p in range(len(cfg.PERIOD_TIMES))
                    if f.shift is not None and p // cfg.PER_SHIFT != f.shift}      # works one shift only
        faculty.append(scheduler.FacultyIn(
            f.id, f.max_per_day, blocked,
            max_run=(f.max_run or 0) if prefs else 0,
            prefer=(f.prefer or "") if prefs else "",
            day_off=(f.day_off if f.day_off is not None else -1) if prefs else -1))
    return subjects, rooms, faculty


def _solve(cfg, ignore=frozenset(), seconds=None, prefs=True):
    subjects, rooms, faculty = _inputs(cfg, ignore, prefs)
    return scheduler.solve(subjects, rooms, faculty, len(cfg.DAYS), len(cfg.PERIOD_TIMES),
                           cfg.NO_STRADDLE, cfg.PER_SHIFT, seconds or cfg.SOLVER_SECONDS,
                           cfg.SOLVER_WORKERS)


def build_and_solve(cfg):
    """Read DB -> solve -> persist on success. Old timetable is kept if solving fails."""
    result = _solve(cfg)
    if result.ok:
        Allocation.query.delete()
        db.session.add_all(
            Allocation(subject_id=s.subject_id, room_id=s.room_id, day=s.day,
                       start=s.start, length=s.length)
            for s in result.sessions
        )
    db.session.add(RunLog(status=result.status, seconds=round(result.seconds, 2),
                          sessions=len(result.sessions), message=result.message[:300]))
    db.session.commit()
    return result


def explain_failure(cfg, probe_seconds=4, max_probes=12):
    """Why was no timetable found? Re-solve with restrictions removed and see what helps.
    Returns a list of plain-English sentences."""
    limited = [f for f in Faculty.query.order_by(Faculty.name) if f.max_run]
    if limited and _solve(cfg, frozenset(), probe_seconds, prefs=False).ok:
        return [f"The 'max periods in a row' limit set for {', '.join(f.name for f in limited)} makes a "
                f"timetable impossible. Raise it (or clear it) on the Faculty page and try again."]
    if not _solve(cfg, "all", probe_seconds).ok:
        out = ["Even with NO blocked slots there is no valid timetable, so the problem is the "
               "amount of teaching, not availability."]
        out += [m for lvl, m in diagnose(cfg) if lvl == "error"][:3]
        out.append("Try: add rooms, reduce weekly hours, raise 'max periods / day', or split "
                   "one teacher's subjects between two teachers.")
        return out

    with_blocks = [f for f in Faculty.query.order_by(Faculty.name) if f.unavailable][:max_probes]
    culprits = [f for f in with_blocks if _solve(cfg, {f.id}, probe_seconds).ok]
    if culprits:
        return [f"Freeing {f.name}'s {len(f.unavailable)} blocked slot(s) would make a "
                f"timetable possible. Open Constraints and remove some of them." for f in culprits]
    names = ", ".join(f.name for f in with_blocks)
    return [f"No single teacher's restrictions are the cause. Several combine to block every "
            f"solution ({names}). Free a few slots for any of them and try again."]


def diagnose(cfg):
    """Cheap checks that explain most infeasible runs BEFORE we call the solver.
    Returns [(level, message)] where level is 'error' or 'warn'."""
    days, per = len(cfg.DAYS), cfg.PER_SHIFT
    shift_grid = days * per                      # periods per week inside ONE shift
    issues = []
    subjects = Subject.query.all()
    rooms = Room.query.all()

    if not subjects:
        return [("error", "Add subjects (teaching assignments) first.")]

    fac_load, fac_shift, sec_load = defaultdict(int), defaultdict(int), defaultdict(int)
    for s in subjects:
        sh = s.section.shift or 0
        if sh >= cfg.N_SHIFTS:
            issues.append(("error", f"{s.section.name}: shift {sh + 1} does not exist in config."))
            continue
        if s.faculty.shift is not None and s.faculty.shift != sh:
            issues.append(("error", f"{s.code}: {s.faculty.name} works in the "
                                    f"{cfg.SHIFT_NAMES[s.faculty.shift]} but {s.section.name} studies in the "
                                    f"{cfg.SHIFT_NAMES[sh]}."))
        for t in s.teachers:                      # lead teacher AND everyone else in the room
            if t.shift is not None and t.shift != sh and t is not s.faculty:
                issues.append(("error", f"{s.code}: {t.name} works in the {cfg.SHIFT_NAMES[t.shift]} but "
                                        f"{s.section.name} studies in the {cfg.SHIFT_NAMES[sh]}."))
            if t.max_run and s.length > t.max_run:
                issues.append(("error", f"{s.code}: a {s.length}-period block cannot fit {t.name}'s "
                                        f"limit of {t.max_run} periods in a row."))
            fac_load[t] += s.hours_per_week
            fac_shift[(t, sh)] += s.hours_per_week
        if not (s.elective or "").strip():
            sec_load[s.section] += s.hours_per_week
        if s.kind == "lab" and s.hours_per_week % s.length:
            issues.append(("error", f"{s.code} ({s.section.name}): lab hours must be a multiple of "
                                    f"{s.length} (one lab block = {s.length} periods)."))
        want = "lab" if s.kind == "lab" else "lecture"
        need = s.students or s.section.strength
        if not any(r.kind == want and r.capacity >= need for r in rooms):
            issues.append(("error", f"{s.code} ({s.section.name}): no {want} room fits {need} students."))

    groups = defaultdict(list)                   # (section, elective) -> members: the class meets ONCE
    for s in subjects:
        if (s.elective or "").strip():
            groups[(s.section, s.elective.strip().lower())].append(s)
    for (sec, name), ms in groups.items():
        sec_load[sec] += ms[0].hours_per_week
        if len({(m.kind, m.hours_per_week, m.length) for m in ms}) > 1:
            issues.append(("error", f"{sec.name} elective '{ms[0].elective}': every subject in the group "
                                    f"needs the same type and hours."))
        if len(ms) < 2:
            issues.append(("warn", f"{sec.name} elective '{ms[0].elective}' has only one subject."))
        everyone = [t.id for m in ms for t in m.teachers]
        if len(set(everyone)) < len(everyone):
            issues.append(("error", f"{sec.name} elective '{ms[0].elective}': two subjects share a teacher, "
                                    f"but they meet at the same time."))

    for f, load in fac_load.items():
        if load > f.max_per_day * days:
            issues.append(("error", f"{f.name}: {load} h/week exceeds the daily cap "
                                    f"({f.max_per_day} x {days} days)."))
        for sh in range(cfg.N_SHIFTS):
            demand = fac_shift.get((f, sh), 0)
            if not demand:
                continue
            blocked = len({(u.day, u.period) for u in f.unavailable
                           if u.period // per == sh and u.day < days})
            free = shift_grid - blocked
            if demand > free:
                issues.append(("error", f"{f.name}: teaches {demand} h in the {cfg.SHIFT_NAMES[sh]} "
                                        f"but only {free} slots are free there."))
            elif demand > 0.85 * free:
                issues.append(("warn", f"{f.name} is at {demand}/{free} free slots in the "
                                       f"{cfg.SHIFT_NAMES[sh]} - very tight."))

    for sec, load in sec_load.items():
        if load > shift_grid:
            issues.append(("error", f"{sec.name}: {load} h/week > {shift_grid} periods in the "
                                    f"{cfg.SHIFT_NAMES[sec.shift or 0]}."))

    for kind in ("lecture", "lab"):
        for sh in range(cfg.N_SHIFTS):
            demand = sum(s.hours_per_week for s in subjects
                         if (s.kind == "lab") == (kind == "lab") and (s.section.shift or 0) == sh)
            supply = sum(1 for r in rooms if r.kind == kind) * shift_grid
            if demand > supply:
                issues.append(("error", f"{cfg.SHIFT_NAMES[sh]}: {kind} demand {demand} h exceeds "
                                        f"room supply {supply} h."))
    return issues


def grid_for(view, entity_id, cfg):
    """Build {day: [cells]} for rendering. A cell is None, or a dict with colspan>=1,
    or the string 'skip' (covered by a previous lab cell)."""
    q = Allocation.query.join(Subject)
    if view == "faculty":
        q = q.filter(Subject.faculty_id == entity_id)
    elif view == "room":
        q = q.filter(Allocation.room_id == entity_id)
    else:
        q = q.filter(Subject.section_id == entity_id)

    n_p = len(cfg.PERIOD_TIMES)
    rows = {d: [None] * n_p for d in range(len(cfg.DAYS))}
    for a in q.all():
        s = a.subject
        more = f" +{len(s.teachers) - 1}" if len(s.teachers) > 1 else ""
        extra = {"section": s.faculty.name + more + " · " + a.room.name,
                 "faculty": s.section.name + " · " + a.room.name,
                 "room": s.section.name + " · " + s.faculty.name}[view]
        prev = rows[a.day][a.start]
        if view == "section" and isinstance(prev, dict) and (s.elective or "").strip():
            prev["code"] += " / " + s.code            # parallel electives share one cell
            prev["name"] += " / " + s.name
            prev["extra"] += " | " + extra
            continue
        rows[a.day][a.start] = {"id": a.id, "code": s.code, "name": s.name, "kind": s.kind,
                                "extra": extra, "span": a.length, "color": s.id % 8,
                                "group": bool((s.elective or "").strip())}
        for k in range(1, a.length):
            rows[a.day][a.start + k] = "skip"
    return rows


def find_substitutes(faculty_id, day, cfg):
    """For each session `faculty_id` teaches on `day`, list colleagues who could cover it:
    not teaching or blocked in those periods, and still under their daily cap.
    Same-department staff are ranked first, then the lightest day. Read-only: it only suggests."""
    absent = db.session.get(Faculty, faculty_id)
    sessions = [a for a in Allocation.query.join(Subject).filter(Allocation.day == day)
                .order_by(Allocation.start)
                if any(t.id == faculty_id for t in a.subject.teachers)]
    others = Faculty.query.filter(Faculty.id != faculty_id).all()

    busy, load = defaultdict(set), defaultdict(int)       # faculty_id -> periods / count that day
    for a in Allocation.query.join(Subject).filter(Allocation.day == day):
        for t in a.subject.teachers:
            for k in range(a.length):
                busy[t.id].add(a.start + k)
            load[t.id] += a.length
    blocked = defaultdict(set)
    for f in others:
        blocked[f.id] = {u.period for u in f.unavailable if u.day == day}

    result = []
    for a in sessions:
        periods = set(range(a.start, a.start + a.length))
        options = []
        for f in others:
            if periods & busy[f.id] or periods & blocked[f.id]:
                continue
            if f.shift is not None and a.start // cfg.PER_SHIFT != f.shift:
                continue
            if load[f.id] + a.length > f.max_per_day:
                continue
            options.append({"name": f.name, "department": f.department,
                            "same_dept": f.department == absent.department, "load": load[f.id]})
        options.sort(key=lambda o: (not o["same_dept"], o["load"], o["name"]))
        s = a.subject
        result.append({"start": a.start, "length": a.length, "when": when(cfg, a.start, a.length),
                       "time": cfg.PERIOD_TIMES[a.start].split("-")[0] + "–" +
                               cfg.PERIOD_TIMES[a.start + a.length - 1].split("-")[1],
                       "code": s.code, "name": s.name,
                       "section": s.section.name, "room": a.room.name, "lab": s.kind == "lab",
                       "options": options})
    return absent, result


# ------------------------------------------------------ manual editing -------
def _occ(a):
    return set(range(a.start, a.start + a.length))


def _run_ok(busy, k, cfg):
    """False if `busy` (a set of periods in one day) holds k+1 periods in a row with no break between."""
    for p0 in range(len(cfg.PERIOD_TIMES) - k):
        if any((p0 + j) in cfg.NO_STRADDLE for j in range(k)):
            continue
        if all((p0 + j) in busy for j in range(k + 1)):
            return False
    return True


def check_placement(a, day, start, cfg, exclude=()):
    """Could allocation `a` legally sit at (day, start)? Mirrors the solver's hard rules.
    Returns (ok, reason, room_id). `exclude` = allocation ids to treat as absent (swaps)."""
    import math
    s, length = a.subject, a.length
    if (s.elective or "").strip():
        return False, f"{s.code} is part of elective '{s.elective}' and runs alongside other subjects; " \
                      f"it cannot be moved on its own.", None
    if not (0 <= day < len(cfg.DAYS)) or start < 0 or start + length > len(cfg.PERIOD_TIMES):
        return False, "Outside the timetable grid.", None
    lo, hi = shift_window(cfg, s.section)
    if start < lo or start + length > hi:
        return False, (f"{s.section.name} studies in the {cfg.SHIFT_NAMES[lo // cfg.PER_SHIFT]}; "
                       f"that period is outside it."), None
    for t in s.teachers:
        if t.shift is not None and start // cfg.PER_SHIFT != t.shift:
            return False, f"{t.name} does not work in that shift.", None
    if any(start + k in cfg.NO_STRADDLE for k in range(length - 1)):
        return False, "A lab cannot run across a break or a shift change.", None
    periods = set(range(start, start + length))
    gone = set(exclude) | {a.id}
    others = (Allocation.query.join(Subject)
              .filter(Allocation.day == day, Allocation.id.notin_(gone)).all())
    mine = {t.id for t in s.teachers}

    for o in others:
        if periods & _occ(o):
            if o.subject.section_id == s.section_id:
                return False, f"{s.section.name} already has a class then.", None
            clash = mine & {t.id for t in o.subject.teachers}
            if clash:
                who = next(t.name for t in s.teachers if t.id in clash)
                return False, f"{who} is teaching another class then.", None
    for t in s.teachers:
        if any(u.day == day and u.period in periods for u in t.unavailable):
            return False, f"{t.name} is unavailable then.", None
        load = sum(o.length for o in others if t.id in {x.id for x in o.subject.teachers})
        if load + length > t.max_per_day:
            return False, f"That exceeds {t.name}'s daily limit of {t.max_per_day} periods.", None
        if t.max_run:
            busy = {q for o in others if t.id in {x.id for x in o.subject.teachers} for q in _occ(o)} | periods
            if not _run_ok(busy, t.max_run, cfg):
                return False, f"That gives {t.name} more than {t.max_run} periods in a row.", None
    cap = math.ceil((s.hours_per_week // length) / len(cfg.DAYS))
    if sum(1 for o in others if o.subject_id == s.id) + 1 > cap:
        return False, f"{s.code} already has a class on that day.", None

    taken = {o.room_id for o in others if periods & _occ(o)}
    if a.room_id not in taken:
        return True, "", a.room_id
    kind = "lab" if s.kind == "lab" else "lecture"
    free = (Room.query.filter(Room.kind == kind, Room.capacity >= (s.students or s.section.strength),
                              Room.id.notin_(taken)).order_by(Room.capacity).first())
    return (True, "", free.id) if free else (False, "No suitable room is free then.", None)


def _swap_partner(a, day, start):
    """The session of the same section starting exactly at (day, start), if a swap is possible."""
    t = (Allocation.query.join(Subject)
         .filter(Subject.section_id == a.subject.section_id, Allocation.day == day,
                 Allocation.start == start, Allocation.id != a.id).first())
    if not t or t.length != a.length:
        return None
    if t.day == a.day and abs(t.start - a.start) < a.length:       # overlapping blocks
        return None
    return t


def plan_move(a, day, start, cfg):
    """-> (ok, reason, kind, [(allocation, day, start, room_id), ...])"""
    ok, why, room = check_placement(a, day, start, cfg)
    if ok:
        return True, "", "move", [(a, day, start, room)]
    t = _swap_partner(a, day, start)
    if t is None:
        return False, why, None, []
    ok1, why1, room1 = check_placement(a, t.day, t.start, cfg, exclude={t.id})
    if not ok1:
        return False, why1, None, []
    ok2, why2, room2 = check_placement(t, a.day, a.start, cfg, exclude={a.id})
    if not ok2:
        return False, f"Swap fails for {t.subject.code}: {why2}", None, []
    return True, "", "swap", [(a, t.day, t.start, room1), (t, a.day, a.start, room2)]


def valid_targets(a, cfg):
    out = []
    lo, hi = shift_window(cfg, a.subject.section)
    for d in range(len(cfg.DAYS)):
        for p in range(lo, hi):
            if (d, p) == (a.day, a.start):
                continue
            ok, _, kind, _ = plan_move(a, d, p, cfg)
            if ok:
                out.append({"d": d, "p": p, "kind": kind})
    return out


def apply_move(alloc_id, day, start, cfg):
    """Validate again on the server (never trust the browser) and persist."""
    a = db.session.get(Allocation, alloc_id)
    if not a:
        return False, "That class no longer exists."
    ok, why, kind, steps = plan_move(a, day, start, cfg)
    if not ok:
        return False, why
    for alloc, d, p, room in steps:
        alloc.day, alloc.start, alloc.room_id = d, p, room
    db.session.commit()
    return True, ("Classes swapped." if kind == "swap" else "Class moved.")