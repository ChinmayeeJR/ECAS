# ECAS — development progress

_Last updated: 2026-12-13_

## Status summary
All phases are implemented. **92 / 92 automated tests pass** (`python -m pytest -q`, about 60 s). Beyond the automated tests:
* the development database was seeded with the demo dataset and served with `python run.py`;
* real HTTP logins with CSRF tokens were exercised for all three roles;
* key pages were screenshotted with headless Edge and reviewed;
* an earlier crawl of every admin, faculty and student URL (98 admin GETs, including all 13 reports × PDF/XLSX/CSV) returned 200, and cross-role access returned 403.

## Phases
| Phase | Scope | Status |
|---|---|---|
| 1 | Project skeleton, config, application factory, extensions, security headers, error pages | Done |
| 2 | Database models with FK / composite FK / UNIQUE / CHECK / partial unique index | Done, tested |
| 3 | Auth (hashing, lockout, safe redirects), RBAC blueprints, profile, notifications | Done, tested |
| 4 | Master-data CRUD (6 resources + registrations), bulk CSV/XLSX import with preview and transactional commit | Done, tested |
| 5 | Sessions, slots (overlap rejection), exam sync, locks, availability, readiness / feasibility report | Done, tested |
| 6 | Algorithms: conflict graph, slot-aware DSATUR (compact/spread + fallback), Best-Fit rooms, seating policies, Kuhn invigilation, 25-check clash detector | Done, tested |
| 7 | Transactional generation pipeline, manual moves / duty replace / lock / regenerate, lifecycle (approve, publish, revisions, supersede), diff-based notifications | Done, tested |
| 8 | 13 reports (PDF with "Page x of y" / XLSX / CSV), hall tickets, duty sheets; dashboards; UI; tests; docs | Done |

## Tests executed (all passing)
| File | Tests | What it proves |
|---|---|---|
| `tests/test_algorithms.py` | 35 | Conflict graph, DSATUR properness, Best-Fit (130 → A100 + C40), BFD packing, scheduler hard constraints, locks, fallback, failure reasons, seat patterns (gap/stagger), branch interleaving, Kuhn maximum matching with re-routing, fairness, own-subject policy, clash detector catching injected violations |
| `tests/test_integration.py` | 25 | End-to-end generation on the demo data, verified with **independent raw SQL**: no student/room/seat/faculty clashes, capacity, own-subject, daily limit, inactive students excluded. Also: compact vs spread, lock preservation, conflict demo refused, insufficient slots, readiness metrics, strict vs best-effort seating, manual move checks, duty replacement eligibility, the lifecycle, and that invalid versions cannot be approved |
| `tests/test_transactions.py` | 5 | Corrupted generator output (clashing timetable, double-booked faculty, ignored availability) is rolled back with zero rows persisted; a failed regeneration leaves the published version intact; DB constraints reject direct double-booking and cross-session references |
| `tests/test_security.py` | 13 (19 with parametrisation) | Login redirect, invalid login, lockout, 403 for students/faculty on admin GET and POST routes, portal isolation, students see only their own published data, CSRF enforced, security headers/cookie flags, XSS escaping, SQL-injection-safe search, open-redirect blocking, disabled users |
| `tests/test_imports_and_web.py` | 8 | Import preview/commit, row errors, all-or-nothing rollback vs skip-invalid, missing columns, bad file type, Excel import, CRUD validation, full web flow (generate → approve → publish → student/faculty views, hall-ticket PDF), slot overlap, shipped `sample_data/` files behave as documented |

Demo generation result (Semester End session):
* 28 exams in 12 slots, spread strategy with no fallback, average minimum gap 1.82 days, 0 same-day pairs;
* 29 room allocations, 543 seats, 31 invigilation duties (1–2 per faculty);
* **0 violations**. The one warning is the deliberately inactive student's registrations being excluded.

## Files
* `config.py`, `run.py`, `requirements.txt`, `.env.example`, `README.md`
* `app/` — models, algorithms, services, routes, templates, static assets (Bootstrap, icons and Chart.js vendored for offline use)
* `tests/` — 5 test modules + `conftest.py`
* `docs/architecture.md`, `docs/database_schema.md` (tables generated from metadata), `docs/algorithms.md`
* `sample_data/` — valid and deliberately invalid import files

## Known limitations / notes
* **Notifications** are in-app only. No e-mail/SMS gateway is configured.
* **Schema migrations:** tables are created with `db.create_all()`. Add Flask-Migrate/Alembic before evolving the schema in production.
* **CSP** allows `'unsafe-inline'` for scripts and styles, because templates use small inline scripts and style attributes. Moving them to files plus nonces would allow a strict CSP.
* **Front-end JS is not browser-tested.** Drag-and-drop moves and charts are verified only through their server endpoints and by visual inspection. The move logic itself is covered server-side.
* **Windows Application Control** on this machine blocked SQLAlchemy's compiled extensions and the `pip.exe` / `flask.exe` launchers. The pure-Python SQLAlchemy build and `python -m …` invocations are used instead (see README).
* SQLite suits a single exam cell. Use PostgreSQL (`DATABASE_URL`) for many concurrent administrators.
* The project directory is not a git repository; nothing has been committed.
