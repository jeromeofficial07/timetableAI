"""Application factory + CLI.

    flask --app app run --debug
    flask --app app seed          # load demo data
"""
import click
from flask import Flask
from flask_wtf import CSRFProtect

from config import Config
from models import Faculty, Room, Section, Subject, db
from views import bp


def ensure_schema(tt):
    """Upgrade a database made by an older version of the app (adds missing columns)."""
    from sqlalchemy import inspect, text
    scols = {c["name"] for c in inspect(db.engine).get_columns("subject")}
    for col, ddl in (("elective", "VARCHAR(40)"), ("students", "INTEGER"), ("lab_periods", "INTEGER")):
        if col not in scols:
            with db.engine.begin() as con:
                con.execute(text(f"ALTER TABLE subject ADD COLUMN {col} {ddl}"))
    fcols = {c["name"] for c in inspect(db.engine).get_columns("faculty")}
    if "shift" not in fcols:                       # NULL = teaches in both shifts (old behaviour)
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE faculty ADD COLUMN shift INTEGER"))
    for col, ddl in (("short", "VARCHAR(12)"), ("prefer", "VARCHAR(8)"), ("max_run", "INTEGER"),
                     ("day_off", "INTEGER")):
        if col not in fcols:
            with db.engine.begin() as con:
                con.execute(text(f"ALTER TABLE faculty ADD COLUMN {col} {ddl}"))
    cols = {c["name"] for c in inspect(db.engine).get_columns("section")}
    if "shift" not in cols:
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE section ADD COLUMN shift INTEGER NOT NULL DEFAULT 0"))
            con.execute(text("DELETE FROM allocation"))
            con.execute(text("DELETE FROM unavailability"))


def create_app(overrides=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)

    # Expose grid settings to templates and views as one object.
    tt = Config()
    for key in ("DAYS", "SHIFTS", "BREAKS_AFTER", "SOLVER_SECONDS", "SOLVER_WORKERS",
                "USE_LLM", "OLLAMA_URL", "OLLAMA_MODEL", "COLLEGE_NAME"):
        if key in app.config:
            setattr(tt, key, app.config[key])
    tt.finalize()
    app.config["TT"] = tt

    CSRFProtect(app)

    from flask import flash, redirect, request
    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def csrf_failed(e):
        flash("Your session expired. Please try again.", "error")
        return redirect(request.referrer or "/dashboard")
    db.init_app(app)
    app.register_blueprint(bp)

    @app.context_processor
    def inject():
        def plabel(p):
            sh, local = divmod(p, tt.PER_SHIFT)
            return f"{tt.SHIFT_NAMES[sh]} · P{local + 1} · {tt.PERIOD_TIMES[p]}"
        return {"TT": tt, "plabel": plabel}

    with app.app_context():
        db.create_all()
        ensure_schema(tt)

    @app.cli.command("seed")
    def seed():
        """Load a realistic demo dataset (idempotent)."""
        if Faculty.query.count():
            click.echo("Data already present - skipping.")
            return
        fac = {n: Faculty(name=n, department=d, max_per_day=4, shift=None) for n, d in [
            ("Dr. Meera Iyer", "CSE"), ("Prof. Arjun Rao", "CSE"), ("Dr. Kavya Nair", "CSE"),
            ("Prof. Imran Sheikh", "CSE"), ("Prof. Sanjay Kumar", "Mathematics"),
            ("Dr. Lakshmi Menon", "ECE"), ("Prof. Ravi Shankar", "ECE"),
            ("Dr. Anita Das", "Humanities")]}
        sec = {n: Section(name=n, strength=s, shift=sh) for n, s, sh in
               [("CSE-3A", 60, 0), ("CSE-3B", 58, 1), ("ECE-3A", 54, 0)]}
        rooms = [Room(name=n, capacity=c, kind=k) for n, c, k in [
            ("LH-101", 70, "lecture"), ("LH-102", 70, "lecture"), ("LH-103", 60, "lecture"),
            ("LH-104", 60, "lecture"), ("Lab-A", 60, "lab"), ("Lab-B", 60, "lab")]]
        plan = [  # (section, code, name, kind, hours, faculty)
            ("CSE-3A", "CS301", "Data Structures", "theory", 3, "Dr. Meera Iyer"),
            ("CSE-3A", "CS302", "Database Systems", "theory", 3, "Prof. Arjun Rao"),
            ("CSE-3A", "CS303", "Operating Systems", "theory", 3, "Dr. Kavya Nair"),
            ("CSE-3A", "MA301", "Discrete Maths", "theory", 3, "Prof. Sanjay Kumar"),
            ("CSE-3A", "HS301", "Communication Skills", "theory", 2, "Dr. Anita Das"),
            ("CSE-3A", "CS3L1", "Data Structures Lab", "lab", 4, "Prof. Imran Sheikh"),
            ("CSE-3B", "CS301", "Data Structures", "theory", 3, "Dr. Kavya Nair"),
            ("CSE-3B", "CS302", "Database Systems", "theory", 3, "Prof. Arjun Rao"),
            ("CSE-3B", "CS303", "Operating Systems", "theory", 3, "Dr. Meera Iyer"),
            ("CSE-3B", "MA301", "Discrete Maths", "theory", 3, "Prof. Sanjay Kumar"),
            ("CSE-3B", "HS301", "Communication Skills", "theory", 2, "Dr. Anita Das"),
            ("CSE-3B", "CS3L1", "Data Structures Lab", "lab", 4, "Prof. Imran Sheikh"),
            ("ECE-3A", "EC301", "Signals & Systems", "theory", 3, "Dr. Lakshmi Menon"),
            ("ECE-3A", "EC302", "Digital Electronics", "theory", 3, "Prof. Ravi Shankar"),
            ("ECE-3A", "EC303", "EM Theory", "theory", 3, "Dr. Lakshmi Menon"),
            ("ECE-3A", "MA302", "Engineering Maths", "theory", 3, "Prof. Sanjay Kumar"),
            ("ECE-3A", "HS301", "Communication Skills", "theory", 2, "Dr. Anita Das"),
            ("ECE-3A", "EC3L1", "Electronics Lab", "lab", 4, "Prof. Ravi Shankar"),
        ]
        db.session.add_all([*fac.values(), *sec.values(), *rooms])
        db.session.flush()
        db.session.add_all(Subject(code=c, name=n, kind=k, hours_per_week=h,
                                   section_id=sec[s].id, faculty_id=fac[f].id)
                           for s, c, n, k, h, f in plan)
        db.session.commit()
        click.echo("Demo data loaded.")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)