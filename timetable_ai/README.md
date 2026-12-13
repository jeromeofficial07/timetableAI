# Timetable AI

Constraint-based timetable allocator for college staff. Flask + SQLite + OR-Tools CP-SAT.

## Run
```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
flask --app app seed          # optional demo data
flask --app app run --debug   # http://127.0.0.1:5000 landing page; sign in with admin / admin123
pytest -q                     # tests
```

## Configure (env vars)
`COLLEGE_NAME` (printed on PDFs), `SECRET_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `DATABASE_URL`, `SOLVER_SECONDS`,
`USE_LLM=1` + `OLLAMA_MODEL` (optional local LLM for the English-to-constraint assistant).
Days, period times and lunch position live in `config.py`.

## Layout
| File | Role |
|---|---|
| `scheduler.py` | Pure CP-SAT model (no Flask). Hard + soft constraints. |
| `services.py` | DB <-> solver glue, pre-flight diagnostics, grid builder |
| `assistant.py` | Natural-language constraint parser (rules, optional LLM with validation) |
| `importer.py` | Excel import (template download, row-level errors, all-or-nothing) |
| `static/js/landing.js`, `gridart.js` | Landing page motion (GSAP + ScrollTrigger + Lenis, vendored in `static/vendor`) |
| `exports.py` | PDF export (ReportLab), one landscape page per timetable |
| `views.py` | Routes (thin), incl. generic edit page |
| `app.py` | App factory, CSRF, `flask seed` |

Before production: change SECRET_KEY and admin password, run behind gunicorn, move to Postgres.
