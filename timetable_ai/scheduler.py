"""Constraint-programming timetable solver (Google OR-Tools CP-SAT).

Pure Python, no Flask / SQLAlchemy imports: it takes plain dataclasses and returns
plain results, so it is unit-testable and can be moved into a worker process later.

The day is ONE flat list of periods (e.g. 10 = 5 in the 1st shift + 5 in the 2nd shift).
Each subject carries a window [lo, hi) = the periods of its section's shift, so a section
is only ever scheduled inside its own shift, while teachers and rooms are shared across
the whole day.

Decision variable
    x[subject, day, start, room] = 1  -> a session of `subject` starts at (day, start) in `room`
    Theory sessions last 1 period, lab sessions last 2 consecutive periods.

Hard constraints
    * every subject gets exactly hours/length sessions, inside its shift window
    * a section, a faculty member and a room are each used at most once per period
    * faculty never scheduled in their unavailable slots, and never above max periods/day
    * a subject has at most ceil(sessions / days) sessions on any one day (spreads the week)
    * labs only in lab rooms, theory only in lecture rooms, room capacity >= section strength
    * labs (2 or 3 periods) never start where they would run over a shift change or a break
    * a teacher with a "max in a row" limit never teaches more than that many periods back to back
    * extra teachers of a subject are busy, blocked and counted against the daily cap too
    * elective groups: subjects sharing a `group` meet at exactly the same (day, period); each keeps
      its own teacher and room, and the section counts as busy once for the whole group

Soft objective (minimised)
    * theory pushed to the early periods of its shift (compact days, fewer gaps)
    * labs pushed to the later periods of the shift
    * teacher wishes: early / late periods, and a preferred free day (never broken, only avoided)
"""
from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

from ortools.sat.python import cp_model


@dataclass
class SubjectIn:
    id: int
    kind: str            # "theory" | "lab"
    hours: int
    section_id: int
    faculty_id: int
    strength: int
    lo: int = 0          # first period this subject may use (inclusive)
    hi: int = 10**6      # end of its window (exclusive)
    group: object = None  # same non-None value (within a section) = elective: runs at the same time
    length: int = 0       # periods per session (0 = default: theory 1, lab 2)
    extra: tuple = ()     # ids of other teachers who must also be free (lab batches, team teaching)


@dataclass
class RoomIn:
    id: int
    kind: str
    capacity: int


@dataclass
class FacultyIn:
    id: int
    max_per_day: int
    blocked: set = field(default_factory=set)   # {(day, period)}
    max_run: int = 0          # most periods in a row (0 = no limit)
    prefer: str = ""          # "early" | "late" | "" (a wish, not a rule)
    day_off: int = -1         # preferred free day (a wish, not a rule)


@dataclass
class Session:
    subject_id: int
    room_id: int
    day: int
    start: int
    length: int


@dataclass
class SolveResult:
    status: str                      # OPTIMAL | FEASIBLE | INFEASIBLE | UNKNOWN | INVALID
    sessions: list
    seconds: float
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("OPTIMAL", "FEASIBLE")


def solve(subjects, rooms, faculty, days: int, periods: int, no_straddle, per_shift: int,
          time_limit: int = 20, workers: int = 8) -> SolveResult:
    t0 = time.time()
    fac = {f.id: f for f in faculty}
    model = cp_model.CpModel()

    def starts_for(length):
        """Start periods where a block of `length` periods crosses no shift change / break."""
        return [p for p in range(periods - length + 1)
                if all((p + k) not in no_straddle for k in range(length - 1))]

    def length_of(s):
        return s.length or (2 if s.kind == "lab" else 1)

    x = {}                                   # (sid, d, p, r) -> BoolVar
    occupancy = defaultdict(list)            # ("sec"|"fac"|"room", id, d, p) -> [vars]
    fac_day_load = defaultdict(list)         # (fid, d) -> [(var, length)]
    cost_terms = []
    members = defaultdict(list)              # group -> [subject]
    for s in subjects:
        if s.group is not None:
            members[s.group].append(s)
    for g, ms in members.items():
        if len({(m.kind, m.hours, m.section_id, length_of(m)) for m in ms}) > 1:
            return SolveResult("INVALID", [], time.time() - t0,
                               "Subjects in one elective group must have the same section, type and hours.")
    xs_by_subject = defaultdict(lambda: defaultdict(list))     # sid -> (d, p) -> [vars]

    for s in subjects:
        length = length_of(s)
        if s.hours % length:
            return SolveResult("INVALID", [], time.time() - t0,
                               f"Lab hours must be a multiple of {length} (subject id {s.id}).")
        n_sessions = s.hours // length
        room_kind = "lab" if s.kind == "lab" else "lecture"
        rooms_ok = [r for r in rooms if r.kind == room_kind and r.capacity >= s.strength]
        starts = [p for p in starts_for(length) if s.lo <= p and p + length <= min(s.hi, periods)]
        team = [s.faculty_id, *[e for e in s.extra if e != s.faculty_id]]
        blocked = set().union(*(fac[t].blocked for t in team))

        mine, per_day = [], defaultdict(list)
        for d in range(days):
            for p in starts:
                if any((d, p + k) in blocked for k in range(length)):
                    continue
                for r in rooms_ok:
                    v = model.NewBoolVar(f"x_{s.id}_{d}_{p}_{r.id}")
                    x[(s.id, d, p, r.id)] = v
                    mine.append(v)
                    per_day[d].append(v)
                    for t in team:
                        fac_day_load[(t, d)].append((v, length))
                    xs_by_subject[s.id][(d, p)].append(v)
                    for k in range(length):
                        if s.group is None:                 # grouped subjects use the shared slot var below
                            occupancy[("sec", s.section_id, d, p + k)].append(v)
                        for t in team:
                            occupancy[("fac", t, d, p + k)].append(v)
                        occupancy[("room", r.id, d, p + k)].append(v)
                    # soft costs, measured inside the shift
                    pos = p % per_shift
                    cost_terms.append((v, pos if length == 1 else (0 if pos >= 2 else 4)))
                    for t in team:                      # teacher wishes (soft)
                        wish = fac[t]
                        if wish.prefer == "early":
                            cost_terms.append((v, 2 * pos))
                        elif wish.prefer == "late":
                            cost_terms.append((v, 2 * (per_shift - 1 - pos)))
                        if wish.day_off == d:
                            cost_terms.append((v, 8 * length))

        if len(mine) < n_sessions:
            return SolveResult("INFEASIBLE", [], time.time() - t0,
                               f"Subject id {s.id} has too few valid slots/rooms.")
        model.Add(sum(mine) == n_sessions)
        cap = math.ceil(n_sessions / days)
        for d, vs in per_day.items():
            model.Add(sum(vs) <= cap)

    # elective groups: one shared "the class is in this slot" variable per (day, start)
    for g, ms in members.items():
        length = length_of(ms[0])
        slots = {key for m in ms for key in xs_by_subject[m.id]}
        for (d, p) in slots:
            y = model.NewBoolVar(f"y_{ms[0].section_id}_{g}_{d}_{p}")
            for m in ms:
                model.Add(sum(xs_by_subject[m.id].get((d, p), [])) == y)   # every member, same slot
            for k in range(length):
                occupancy[("sec", ms[0].section_id, d, p + k)].append(y)

    for vs in occupancy.values():
        if len(vs) > 1:
            model.AddAtMostOne(vs)

    for f in faculty:                       # "no more than k periods in a row" (hard)
        k = f.max_run
        if not k:
            continue
        for d in range(days):
            for p0 in range(periods - k):
                if any((p0 + j) in no_straddle for j in range(k)):     # a break or shift change sits inside
                    continue
                lits = [v for q in range(p0, p0 + k + 1) for v in occupancy.get(("fac", f.id, d, q), [])]
                if len(lits) > k:
                    model.Add(sum(lits) <= k)

    for (fid, _d), items in fac_day_load.items():
        model.Add(sum(v * ln for v, ln in items) <= fac[fid].max_per_day)

    model.Minimize(sum(v * c for v, c in cost_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = 7            # reproducible runs
    status = solver.Solve(model)
    name = solver.StatusName(status)
    elapsed = time.time() - t0

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return SolveResult(name, [], elapsed, "No timetable satisfies all hard constraints.")

    len_of = {s.id: length_of(s) for s in subjects}
    out = []
    for (sid, d, p, rid), v in x.items():
        if solver.BooleanValue(v):
            out.append(Session(sid, rid, d, p, len_of[sid]))
    return SolveResult(name, out, elapsed, f"Objective {solver.ObjectiveValue():.0f}")