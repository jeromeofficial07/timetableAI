"""Central configuration. Everything environment-specific comes from env vars."""
import os

_db_url = os.environ.get("DATABASE_URL", "sqlite:///timetable.db")
if _db_url.startswith("postgres://"):                     # Render / Heroku style URL
    _db_url = _db_url.replace("postgres://", "postgresql://", 1)


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-in-production")
    SQLALCHEMY_DATABASE_URI = _db_url
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024   # reject uploads over 2 MB

    # Single admin account for the MVP. Replace with a User table + roles later.
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")

    COLLEGE_NAME = os.environ.get("COLLEGE_NAME", "St. Joseph's College (Autonomous), Tiruchirappalli")
    DEPARTMENT = os.environ.get("DEPARTMENT", "Department of Computer Science")   # printed under the college name

    # ---- Timetable grid ------------------------------------------------
    # Name your days however your college does. Examples:
    #   DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    #   DAYS = ["Day A", "Day B", "Day C", "Day D", "Day E", "Day F"]     # day-order system
    DAYS = ["Day A", "Day B", "Day C", "Day D", "Day E", "Day F"]

    # Two shifts, 5 periods each. EDIT THE TIMES to match your college.
    # Every shift must have the same number of periods. Each section belongs to ONE shift.
    # Teachers and rooms are shared between shifts (they can work in both).
    SHIFTS = [
        {"name": "1st Shift", "periods": ["08:00-08:50", "08:50-09:40", "09:50-10:40",
                                          "10:40-11:30", "11:30-12:20"]},
        {"name": "2nd Shift", "periods": ["13:00-13:50", "13:50-14:40", "14:50-15:40",
                                          "15:40-16:30", "16:30-17:20"]},
    ]

    # Short breaks INSIDE a shift: list the period numbers (1-based) after which a break falls,
    # e.g. [3] = break after the 3rd period of each shift. Labs never run across a break.
    # Leave empty if there is no break.
    BREAKS_AFTER = []

    # ---- Solver --------------------------------------------------------
    SOLVER_SECONDS = int(os.environ.get("SOLVER_SECONDS", 20))
    SOLVER_WORKERS = int(os.environ.get("SOLVER_WORKERS", 8))

    # ---- Optional local LLM for the natural-language assistant ----------
    # The assistant ALWAYS works without it (rule-based parser). Enable with USE_LLM=1.
    USE_LLM = os.environ.get("USE_LLM", "0") == "1"
    OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b")

    def finalize(self):
        """Compute the derived values the rest of the app uses. Call once after overrides."""
        self.PER_SHIFT = len(self.SHIFTS[0]["periods"])
        if any(len(s["periods"]) != self.PER_SHIFT for s in self.SHIFTS):
            raise ValueError("Every shift in Config.SHIFTS must have the same number of periods.")
        self.N_SHIFTS = len(self.SHIFTS)
        self.SHIFT_NAMES = [s["name"] for s in self.SHIFTS]
        self.PERIOD_TIMES = [t for s in self.SHIFTS for t in s["periods"]]      # flat, whole day
        # A 2-period lab may not START where it would run over a shift change or a break.
        self.NO_STRADDLE = {sh * self.PER_SHIFT + self.PER_SHIFT - 1 for sh in range(self.N_SHIFTS)}
        self.NO_STRADDLE |= {sh * self.PER_SHIFT + b - 1 for sh in range(self.N_SHIFTS)
                             for b in self.BREAKS_AFTER if 1 <= b < self.PER_SHIFT}
        return self