"""Run with:  pytest -q   (from the project root)"""
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # type: ignore[import-not-found]

from app import create_app
from models import Allocation, Faculty, Subject, Unavailability, db


@pytest.fixture()
def client():
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False,
                      "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "SOLVER_SECONDS": 15})
    runner = app.test_cli_runner()
    with app.app_context():
        db.create_all()
        runner.invoke(args=["seed"])
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "admin123"})
    c.app = app
    return c


def assert_conflict_free(app):
    with app.app_context():
        busy = Counter()
        for a in Allocation.query.all():
            s = a.subject
            for k in range(a.length):
                for key in (("sec", s.section_id), ("fac", s.faculty_id), ("room", a.room_id)):
                    busy[(*key, a.day, a.start + k)] += 1
        assert max(busy.values()) == 1, "double booking found"
        # every subject received exactly its weekly hours
        for s in Subject.query.all():
            assert sum(a.length for a in s.allocations) == s.hours_per_week
        # labs never straddle lunch (periods 0-3 | 4-6)
        for a in Allocation.query.filter(Allocation.length == 2):
            assert (a.start < 4) == (a.start + 1 < 4)
        # availability respected
        blocked = {(u.faculty_id, u.day, u.period) for u in Unavailability.query.all()}
        for a in Allocation.query.all():
            s = a.subject
            for k in range(a.length):
                assert (s.faculty_id, a.day, a.start + k) not in blocked
        # every class sits inside its section's shift; labs never cross the shift boundary
        per = app.config["TT"].PER_SHIFT
        for a in Allocation.query.all():
            lo = (a.subject.section.shift or 0) * per
            assert lo <= a.start and a.start + a.length <= lo + per


def test_login_required(client):
    anon = client.application.test_client()
    assert anon.get("/dashboard").status_code == 302
    assert anon.get("/").status_code == 200            # public landing page
    assert anon.get("/login").status_code == 200


def test_generate_is_conflict_free(client):
    r = client.post("/generate", follow_redirects=True)
    assert r.status_code == 200 and b"Timetable generated" in r.data
    assert_conflict_free(client.app)


def test_ai_constraint_is_honoured(client):
    r = client.post("/constraints/ai", data={"text": "Dr. Meera is unavailable on Monday morning"},
                    follow_redirects=True)
    assert b"blocked 4 slot" in r.data
    client.post("/generate")
    assert_conflict_free(client.app)
    with client.app.app_context():
        meera = Faculty.query.filter_by(name="Dr. Meera Iyer").one()
        assert not [a for a in Allocation.query.join(Subject)
                    .filter(Subject.faculty_id == meera.id, Allocation.day == 0, Allocation.start < 4)]


def test_ai_rejects_unknown_faculty(client):
    r = client.post("/constraints/ai", data={"text": "Nobody is free on Friday"}, follow_redirects=True)
    assert b"couldn" in r.data


def test_infeasible_keeps_old_timetable(client):
    client.post("/generate")
    with client.app.app_context():
        before = Allocation.query.count()
        sanjay = Faculty.query.filter_by(name="Prof. Sanjay Kumar").one()
        for d in range(5):
            for p in range(7):
                db.session.add(Unavailability(faculty_id=sanjay.id, day=d, period=p))
        db.session.commit()
    r = client.post("/generate", follow_redirects=True)
    assert b"Prof. Sanjay Kumar" in r.data                   # pre-flight check names the teacher
    with client.app.app_context():
        assert Allocation.query.count() == before
        import services
        lines = services.explain_failure(client.app.config["TT"], probe_seconds=5)
        assert any("Prof. Sanjay Kumar" in l and "blocked slot" in l for l in lines)


def test_pages_render(client):
    client.post("/generate")
    for url in ("/", "/dashboard", "/faculty", "/rooms", "/sections", "/subjects", "/constraints",
                "/timetable", "/timetable?view=faculty", "/timetable?view=room",
                "/timetable/export.csv"):
        assert client.get(url).status_code == 200, url


# ------------------------------------------------------------ edit + import ----
import io

from openpyxl import Workbook

from importer import HEADERS, import_workbook, make_template
from models import Room, Section


def _xlsx(sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(HEADERS[name])
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_edit_faculty_and_validation(client):
    with client.app.app_context():
        fid = Faculty.query.first().id
    assert client.get(f"/edit/faculty/{fid}").status_code == 200
    r = client.post(f"/edit/faculty/{fid}", data={"name": "Dr. Renamed", "department": "IT",
                                                  "max_per_day": "3"}, follow_redirects=True)
    assert b"Changes saved" in r.data and b"Dr. Renamed" in r.data
    r = client.post(f"/edit/faculty/{fid}", data={"name": "X", "department": "", "max_per_day": "99"},
                    follow_redirects=True)
    assert b"Invalid input" in r.data
    assert client.get("/edit/nonsense/1").status_code == 404


def test_edit_subject_clears_its_stale_sessions(client):
    client.post("/generate")
    with client.app.app_context():
        s = Subject.query.filter_by(kind="theory").first()
        sid, sec, fac = s.id, s.section_id, s.faculty_id
        assert Allocation.query.filter_by(subject_id=sid).count() > 0
    client.post(f"/edit/subjects/{sid}", data={"code": "NEW1", "name": "Renamed", "kind": "theory",
                "hours_per_week": "3", "section_id": sec, "faculty_id": fac})
    with client.app.app_context():
        assert Allocation.query.filter_by(subject_id=sid).count() == 0
        assert db.session.get(Subject, sid).hours_per_week == 3


def test_import_creates_and_updates(client):
    f = _xlsx({"Faculty": [["Dr. New Person", "EEE", 4]],
               "Sections": [["EEE-1A", 40]],
               "Rooms": [["LH-900", 50, "Lecture"], ["Lab-Z", 50, "lab"]],
               "Subjects": [["EE101", "Basics", "EEE-1A", "Dr. New Person", "Theory", 4],
                            ["EE1L1", "Basics Lab", "EEE-1A", "Dr. New Person", "Lab", 2]]})
    with client.app.app_context():
        counts, errors = import_workbook(f)
        assert not errors and counts["Subject created"] == 2
        assert Room.query.filter_by(name="Lab-Z").one().kind == "lab"
        # importing again updates instead of duplicating
        f2 = _xlsx({"Sections": [["eee-1a", 45]]})
        counts, errors = import_workbook(f2)
        assert counts["Section updated"] == 1 and Section.query.filter_by(name="EEE-1A").count() == 1


def test_import_is_all_or_nothing(client):
    f = _xlsx({"Faculty": [["Should Not Exist", "X", 4]],
               "Rooms": [["R1", 30, "Cinema"]],
               "Subjects": [["Z1", "Z", "NoSuchSection", "Should Not Exist", "Lab", 3]]})
    with client.app.app_context():
        counts, errors = import_workbook(f)
        assert len(errors) == 2 and "Rooms row 2" in errors[0]
        assert Faculty.query.filter_by(name="Should Not Exist").count() == 0


def test_import_rejects_junk_and_serves_template(client):
    with client.app.app_context():
        assert import_workbook(io.BytesIO(b"not excel"))[1]
        assert not import_workbook(io.BytesIO(make_template()))[1] is None
    assert client.get("/import/template.xlsx").status_code == 200
    r = client.post("/import", data={"file": (io.BytesIO(b"x"), "a.txt")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert b"Choose an .xlsx" in r.data
    assert client.get("/import").status_code == 200


def test_substitute_finder(client):
    client.post("/generate")
    with client.app.app_context():
        meera = Faculty.query.filter_by(name="Dr. Meera Iyer").one()
        # pick a day on which she actually teaches
        a = Allocation.query.join(Subject).filter(Subject.faculty_id == meera.id).first()
        fid, day, start, length = meera.id, a.day, a.start, a.length
    r = client.get(f"/substitute?faculty_id={fid}&day={day}")
    assert r.status_code == 200 and b"chip" in r.data
    from services import find_substitutes
    with client.app.app_context():
        absent, plan = find_substitutes(fid, day, client.app.config["TT"])
        for s in plan:
            for o in s["options"]:
                other = Faculty.query.filter_by(name=o["name"]).one()
                busy = {a.start + k for a in Allocation.query.join(Subject)
                        .filter(Subject.faculty_id == other.id, Allocation.day == day) for k in range(a.length)}
                assert not (busy & set(range(s["start"], s["start"] + s["length"])))


def test_dashboard_checklist(client):
    assert b"Getting started" in client.get("/dashboard").data       # no timetable yet
    client.post("/generate")
    assert b"Getting started" not in client.get("/dashboard").data   # everything done


def test_pdf_export(client):
    client.post("/generate")
    r = client.get("/timetable/export.pdf?view=section&id=1")
    assert r.status_code == 200 and r.data.startswith(b"%PDF")
    allp = client.get("/timetable/export.pdf?view=faculty&all=1")
    assert allp.data.startswith(b"%PDF") and len(allp.data) > len(r.data)
    assert client.get("/timetable/export.pdf?view=bogus").status_code == 404
