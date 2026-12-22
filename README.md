# ECAS — Exam Cell Automation Suite

A full-stack examination management system for a college exam cell. It turns registrations, rooms, slots and faculty into a timetable, room allocations, student seat plans and invigilation duties, and it guarantees that every one of them is conflict-free. Each schedule passes an independent validation engine (25 checks) before it can be approved and published to students and faculty.

| | |
|---|---|
| Backend | Python 3.11+ · Flask 3 (Blueprints) · SQLAlchemy 2 (ORM, no raw string SQL) |
| Database | **SQLite** by default (single ACID file, FK/UNIQUE/CHECK enforced); **PostgreSQL** via `DATABASE_URL` |
| Frontend | Jinja2 · Bootstrap 5.3 · Bootstrap Icons · Chart.js (all vendored: works offline) · vanilla JS |
| Reports | ReportLab (PDF, with "Page x of y") · openpyxl (Excel) · CSV |
| Security | Flask-Login, Werkzeug password hashing, Flask-WTF CSRF, server-side RBAC, lockout, CSP headers |

## Why SQLite (and when to use PostgreSQL)
An exam cell is one institution with a few concurrent administrators. SQLite is zero-administration, and it enforces every integrity rule ECAS relies on: foreign keys (turned on per connection), composite foreign keys, UNIQUE constraints, CHECK constraints and partial unique indexes. So "no student double-booked", "no seat used twice" and "only one published version per session" hold at the **database level**, not just in Python. All access goes through SQLAlchemy, so a larger deployment can set `DATABASE_URL=postgresql+psycopg://…` without code changes. The constraints are written to be portable.

## Quick start (Windows / PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env            # then set SECRET_KEY
.venv\Scripts\python -m flask --app run seed-demo   # creates instance/ecas.db with demo data + a published schedule
.venv\Scripts\python run.py               # http://127.0.0.1:5000
```
macOS/Linux: use `.venv/bin/...` instead of `.venv\Scripts\...`.

> **Windows Application Control note.** If importing SQLAlchemy fails with
> `DLL load failed while importing _util_cy … blocked by an Application Control policy`,
> install the pure-Python build (same API, slightly slower):
> ```
> set DISABLE_SQLALCHEMY_CEXT=1
> .venv\Scripts\python -m pip install --force-reinstall --no-deps --no-binary sqlalchemy "sqlalchemy==2.1.10"
> ```
> The same applies if `pip.exe` or `flask.exe` is blocked: use `python -m pip` and `python -m flask`.

### Demo logins
| Role | Username | Password |
|---|---|---|
| Administrator | `admin` | `Admin@123` |
| Faculty | `CSF01` (any `XXF##` code) | `Faculty@123` |
| Student | `1EC25CS001` (any USN) | `Student@123` |

Imported users get the password `Welcome@123` and should change it under *Profile*.

### CLI
| Command | Purpose |
|---|---|
| `python -m flask --app run init-db` | Create tables + roles + `admin/Admin@123` (empty institution) |
| `python -m flask --app run seed-demo [--no-schedule]` | **Destructive.** Reset and load the demo dataset |
| `python -m flask --app run reset-db --yes` | **Destructive.** Drop and recreate all tables |
| `python -m flask --app run create-admin USERNAME` | Create or reset an administrator (prompts for password) |

### Tests
```powershell
.venv\Scripts\python -m pytest -q
```
92 tests cover the algorithms, end-to-end generation (checked with independent raw-SQL queries), seating policies, manual changes, the lifecycle, transactions/rollback, security and imports. See `DEVELOPMENT_PROGRESS.md`.

## Demo dataset
* 4 departments (CSE, ECE, ME, ISE), semesters 3/5/7, 180 students (1 inactive), 6 backlog registrations
* 28 subjects (24 core + 4 cross-department/elective), 22 faculty (1 inactive) with subject mappings and ~12 % unavailability
* 11 rooms (one marked unavailable) with row × column layouts
* Sessions:
  1. **Semester End Examination – January 2027.** Spread strategy, ≤ 1 exam/day, generated + approved + **published**.
  2. **Internal Assessment 2 – February 2027.** Draft, compact strategy, best-effort seating. Generate it yourself.
  3. **Supplementary Examination – Conflict Demo.** Two exams that share students are *locked* into the same slot, and there are too few slots. Its readiness check and the generator both refuse it with an explanation.

## Typical workflow
1. **Master data** (or **Bulk Import**, with CSV/XLSX templates, preview and all-or-nothing commit). Sample files are in `sample_data/`.
2. **Sessions → New session**: pick departments/semesters (exams are synced from subjects), add slots, and set policies (strategy, daily limit, seating separation, invigilator ratio, own-subject rule). Optionally lock exams or mark faculty availability.
3. **Readiness**: a conflict graph, a lower bound on slots, capacity and invigilator feasibility, and blocking issues.
4. **Generate**: DSATUR timetable → Best-Fit rooms → seating → Kuhn invigilation → independent validation, all in **one transaction**. A failure rolls back and is logged as a generation run with reasons. The published schedule is never touched.
5. Review the timetable (drag-and-drop moves are re-validated), the seat plan, duties (replace/lock/regenerate) and the validation report.
6. **Approve → Publish.** Students and faculty are notified. Editing a published schedule creates a new revision. Publishing it supersedes the previous one.
7. **Reports**: 13 reports, each as PDF / Excel / CSV. Students download their timetable and hall ticket. Faculty download their duty sheet.

## Project layout
```
config.py, run.py               configuration and entry point
app/__init__.py                 application factory, security headers, error pages
app/models/                     SQLAlchemy models (academic, auth, exam, schedule, system)
app/algorithms/                 pure-Python engine: conflict graph, DSATUR, best-fit, seating, Kuhn, clash detection
app/services/                   application services (DB <-> algorithms, transactions, workflow, reports, imports)
app/routes/                     blueprints: auth, common, admin/*, faculty, student
app/templates/, app/static/     Jinja2 templates, CSS/JS, vendored Bootstrap / icons / Chart.js
tests/                          pytest suite
docs/                           architecture, database schema, algorithms
sample_data/                    example import files (valid and with deliberate errors)
```

## Production notes
* Set a strong `SECRET_KEY`, serve over HTTPS with `SESSION_COOKIE_SECURE=1`, and run behind a WSGI server (e.g. `waitress-serve --call run:create_app` on Windows, or gunicorn).
* For multiple concurrent administrators, use PostgreSQL. Tables are created with `db.create_all()`. For schema evolution in production, add Flask-Migrate/Alembic.
* `instance/` holds the SQLite database and temporary import previews (pruned after 24 h). Back it up / keep it out of version control.
