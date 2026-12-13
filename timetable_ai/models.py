"""Database models. Days and periods are stored as 0-based integers."""
import re
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

_TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "sir", "madam", "rev", "fr", "sr"}


class Faculty(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True)
    department = db.Column(db.String(60), nullable=False, default="General")
    max_per_day = db.Column(db.Integer, nullable=False, default=4)
    shift = db.Column(db.Integer, nullable=True)      # 0 = 1st shift, 1 = 2nd shift, None = both
    short = db.Column(db.String(12), nullable=True)   # abbreviation printed on timetables (GA, AVJ...)
    # Preferences. "prefer" and "day_off" are wishes (the solver tries); "max_run" is a hard limit.
    prefer = db.Column(db.String(8), nullable=True)   # "early" | "late" | None
    max_run = db.Column(db.Integer, nullable=True)    # most periods in a row without a gap
    day_off = db.Column(db.Integer, nullable=True)    # preferred free day (index into DAYS)

    subjects = db.relationship("Subject", back_populates="faculty")
    unavailable = db.relationship(
        "Unavailability", cascade="all, delete-orphan", back_populates="faculty"
    )


def _abbr(self):
    """The printed short name: the one typed in, otherwise built from the name's initials."""
    if self.short:
        return self.short
    words = [w for w in re.findall(r"[A-Za-z]+", self.name) if w.lower() not in _TITLES]
    if len(words) == 1 and words[0].isupper():
        return words[0]
    return "".join(w[0].upper() for w in words) or self.name[:3].upper()


Faculty.abbr = property(_abbr)


class Unavailability(db.Model):
    """A (day, period) when a faculty member cannot teach."""
    __table_args__ = (db.UniqueConstraint("faculty_id", "day", "period"),)
    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey("faculty.id"), nullable=False)
    day = db.Column(db.Integer, nullable=False)
    period = db.Column(db.Integer, nullable=False)

    faculty = db.relationship("Faculty", back_populates="unavailable")


class Room(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(40), nullable=False, unique=True)
    capacity = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="lecture")  # lecture | lab


class Section(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(40), nullable=False, unique=True)
    strength = db.Column(db.Integer, nullable=False)
    shift = db.Column(db.Integer, nullable=False, default=0)     # 0 = 1st shift, 1 = 2nd shift

    subjects = db.relationship("Subject", back_populates="section")


# Extra teachers who are in the room with the lead teacher (lab batches, team teaching).
subject_cofaculty = db.Table(
    "subject_cofaculty",
    db.Column("subject_id", db.Integer, db.ForeignKey("subject.id"), primary_key=True),
    db.Column("faculty_id", db.Integer, db.ForeignKey("faculty.id"), primary_key=True),
)


class Subject(db.Model):
    """One teaching assignment: faculty X teaches subject Y to section Z."""
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="theory")  # theory | lab
    hours_per_week = db.Column(db.Integer, nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey("section.id"), nullable=False)
    faculty_id = db.Column(db.Integer, db.ForeignKey("faculty.id"), nullable=False)
    # Subjects of ONE section with the same elective name run in the SAME periods
    # (the class splits: some students take one, some the other). Blank = normal subject.
    elective = db.Column(db.String(40), nullable=True)
    students = db.Column(db.Integer, nullable=True)      # students in this subject (blank = whole section)
    lab_periods = db.Column(db.Integer, nullable=True)   # labs only: length of one lab block (2 or 3)

    section = db.relationship("Section", back_populates="subjects")
    faculty = db.relationship("Faculty", back_populates="subjects")
    co_faculty = db.relationship("Faculty", secondary=subject_cofaculty, backref="co_subjects")
    allocations = db.relationship("Allocation", cascade="all, delete-orphan",
                                  back_populates="subject")

    @property
    def length(self):
        """Periods in ONE session: 1 for theory, 2 or 3 for a lab block."""
        return (self.lab_periods or 2) if self.kind == "lab" else 1

    @property
    def teachers(self):
        """Lead teacher first, then everyone else who is in the room."""
        return [self.faculty] + [f for f in self.co_faculty if f.id != self.faculty_id]


class Allocation(db.Model):
    """A scheduled session. Labs have length 2 (two consecutive periods)."""
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subject.id"), nullable=False)
    room_id = db.Column(db.Integer, db.ForeignKey("room.id"), nullable=False)
    day = db.Column(db.Integer, nullable=False)
    start = db.Column(db.Integer, nullable=False)
    length = db.Column(db.Integer, nullable=False, default=1)

    subject = db.relationship("Subject", back_populates="allocations")
    room = db.relationship("Room")


class RunLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    status = db.Column(db.String(20), nullable=False)
    seconds = db.Column(db.Float, nullable=False, default=0)
    sessions = db.Column(db.Integer, nullable=False, default=0)
    message = db.Column(db.String(300), default="")


class Snapshot(db.Model):
    """A saved copy of the whole timetable, so versions can be compared or restored."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    auto = db.Column(db.Boolean, nullable=False, default=False)     # saved automatically before a regenerate

    items = db.relationship("SnapshotItem", cascade="all, delete-orphan", back_populates="snapshot")


class SnapshotItem(db.Model):
    """One session, stored by NAMES (not ids) so a version survives later edits to the data."""
    id = db.Column(db.Integer, primary_key=True)
    snapshot_id = db.Column(db.Integer, db.ForeignKey("snapshot.id"), nullable=False)
    section_name = db.Column(db.String(40), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    subject_name = db.Column(db.String(100), nullable=False)
    faculty_name = db.Column(db.String(80), nullable=False)
    room_name = db.Column(db.String(40), nullable=False)
    day = db.Column(db.Integer, nullable=False)
    start = db.Column(db.Integer, nullable=False)
    length = db.Column(db.Integer, nullable=False, default=1)

    snapshot = db.relationship("Snapshot", back_populates="items")