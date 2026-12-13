"""Saved timetable versions: save, restore and compare.

A version stores sessions by NAME (section, subject code, room), not by database id,
so it still makes sense after the data has been edited. Restoring maps the names back to
today's records and reports anything that no longer exists.
"""
from collections import defaultdict
from datetime import datetime

import services
from models import Allocation, Room, Section, Snapshot, SnapshotItem, Subject, db

KEEP_AUTO = 5          # automatic "before regenerate" versions kept


def _current_rows():
    """The live timetable as plain tuples: (section, code, subject, faculty, room, day, start, length)."""
    q = Allocation.query.join(Subject).join(Section).order_by(Section.name, Subject.code, Allocation.day,
                                                              Allocation.start)
    return [(a.subject.section.name, a.subject.code, a.subject.name, a.subject.faculty.name,
             a.room.name, a.day, a.start, a.length) for a in q]


def save(name, auto=False):
    """Save the current timetable. Returns the snapshot, or None when there is nothing to save."""
    rows = _current_rows()
    if not rows:
        return None
    snap = Snapshot(name=(name or "").strip()[:80] or f"Version {datetime.now():%d %b %H:%M}", auto=auto)
    snap.items = [SnapshotItem(section_name=r[0], code=r[1], subject_name=r[2], faculty_name=r[3],
                               room_name=r[4], day=r[5], start=r[6], length=r[7]) for r in rows]
    db.session.add(snap)
    db.session.flush()
    if auto:                                   # keep only the newest few automatic versions
        old = (Snapshot.query.filter_by(auto=True).order_by(Snapshot.id.desc()).offset(KEEP_AUTO).all())
        for o in old:
            db.session.delete(o)
    db.session.commit()
    return snap


def rows_of(ref):
    """Rows for 'current' or a snapshot id. Returns (label, rows) or (None, None) if unknown."""
    if ref == "current":
        return "Current timetable", _current_rows()
    snap = db.session.get(Snapshot, int(ref)) if str(ref).isdigit() else None
    if not snap:
        return None, None
    return snap.name, [(i.section_name, i.code, i.subject_name, i.faculty_name, i.room_name,
                        i.day, i.start, i.length) for i in snap.items]


def restore(snap_id):
    """Replace the live timetable with a saved one. Returns (restored, skipped, mismatched subjects)."""
    snap = db.session.get(Snapshot, snap_id)
    if not snap:
        return 0, 0, 0
    subjects = {(s.section.name, s.code): s for s in Subject.query.all()}
    rooms = {r.name: r for r in Room.query.all()}
    Allocation.query.delete()
    done = skipped = 0
    for i in snap.items:
        s, r = subjects.get((i.section_name, i.code)), rooms.get(i.room_name)
        if not s or not r:
            skipped += 1
            continue
        db.session.add(Allocation(subject_id=s.id, room_id=r.id, day=i.day, start=i.start, length=i.length))
        done += 1
    db.session.flush()
    bad = sum(1 for s in Subject.query.all()
              if sum(a.length for a in s.allocations) != s.hours_per_week)
    db.session.commit()
    return done, skipped, bad


def compare(ref_a, ref_b, cfg):
    """What changed going from A to B. Returns a dict, or None if either side is unknown."""
    label_a, rows_a = rows_of(ref_a)
    label_b, rows_b = rows_of(ref_b)
    if rows_a is None or rows_b is None:
        return None

    def by_subject(rows):
        out = defaultdict(lambda: {"name": "", "faculty": "", "slots": {}})
        for sec, code, name, fac, room, day, start, length in rows:
            e = out[(sec, code)]
            e["name"], e["faculty"] = name, fac
            e["slots"][(day, start, length)] = room
        return out

    A, B = by_subject(rows_a), by_subject(rows_b)

    def slot(k):
        d, st, ln = k
        return f"{cfg.DAYS[d]} {services.when(cfg, st, ln)}" if d < len(cfg.DAYS) else f"day {d + 1}"

    changes, same = [], 0
    for key in sorted(set(A) | set(B)):
        sec, code = key
        a, b = A.get(key), B.get(key)
        name = (b or a)["name"]
        if a is None:
            changes.append((sec, code, name, "added", "New subject: " + ", ".join(slot(k) for k in sorted(b["slots"]))))
            continue
        if b is None:
            changes.append((sec, code, name, "removed", "Subject no longer scheduled"))
            continue
        gone = sorted(set(a["slots"]) - set(b["slots"]))
        new = sorted(set(b["slots"]) - set(a["slots"]))
        kept = set(a["slots"]) & set(b["slots"])
        rooms = [k for k in kept if a["slots"][k] != b["slots"][k]]
        same += len(kept) - len(rooms)
        for old_slot, new_slot in zip(gone, new):
            changes.append((sec, code, name, "moved", f"{slot(old_slot)}  →  {slot(new_slot)}"))
        for old_slot in gone[len(new):]:
            changes.append((sec, code, name, "removed", f"{slot(old_slot)} no longer used"))
        for new_slot in new[len(gone):]:
            changes.append((sec, code, name, "added", f"{slot(new_slot)} now used"))
        for k in rooms:
            changes.append((sec, code, name, "room", f"{slot(k)}: {a['slots'][k]}  →  {b['slots'][k]}"))
        if a["faculty"] != b["faculty"]:
            changes.append((sec, code, name, "teacher", f"{a['faculty']}  →  {b['faculty']}"))
    return {"a": label_a, "b": label_b, "total_a": len(rows_a), "total_b": len(rows_b),
            "unchanged": same, "changes": [dict(zip(("section", "code", "name", "kind", "text"), c))
                                            for c in changes]}