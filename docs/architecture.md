# ECAS architecture

## Layers
```
Browser (Jinja2 + Bootstrap 5 + vanilla JS + Chart.js)
   │  HTTP (CSRF-protected forms, small JSON endpoints)
Routes / Blueprints      app/routes/          presentation, RBAC, input parsing, flash messages
   │
Services                 app/services/        transactions, workflow, DB <-> plain data, reports, imports
   │                        │
Algorithms (pure)        app/algorithms/      conflict graph, DSATUR, Best-Fit, seating, Kuhn, clash detection
   │
Models (SQLAlchemy)      app/models/          tables + FK / UNIQUE / CHECK constraints
   │
SQLite (default) / PostgreSQL (DATABASE_URL)
```
Rules:
* algorithms never import Flask or the DB, so they are unit-tested in isolation;
* routes never run scheduling logic themselves;
* all DB access goes through the SQLAlchemy ORM / bound expressions, never string-concatenated SQL.

## Blueprints
| Blueprint | Prefix | Access | Contents |
|---|---|---|---|
| `auth` | `/` | public | login (lockout, safe `next`), logout (POST) |
| `common` | `/` | any logged-in user | profile, password change, notifications |
| `admin` | `/admin` | **admin only**, via a `before_request` guard on the whole blueprint | dashboard, master-data CRUD, bulk import, sessions/slots/exams, availability, readiness, generation runs, versions (timetable, graph, seating, invigilation, validation), workflow, reports, users, audit, announcements |
| `faculty` | `/faculty` | faculty only | dashboard, duties (published only), duty-sheet PDF |
| `student` | `/student` | students only | dashboard, timetable, seating (published only), timetable PDF, hall ticket |

The sidebar only shows what a role can use, but this is cosmetic: every protected route is enforced on the server (`utils/security.role_required` plus per-blueprint `before_request`). `tests/test_security.py` checks that students and faculty get **403** on admin URLs, including POST endpoints.

## Services
| Module | Responsibility |
|---|---|
| `data_loader` | Build algorithm inputs (`SessionInputs`) from the DB: eligible exams and students (inactive excluded), slots, usable rooms, faculty, unavailability |
| `timetable_service` | Exam sync, readiness/feasibility, **generate** (full pipeline), move/lock/unlock exam, timetable grid |
| `room_service` / `seating_service` | Room plans and utilisation; student seating, seat-plan grids, listings |
| `invigilation_service` | Positions, Kuhn allocation, unfilled-position diagnostics, replace/lock/regenerate duties, workload |
| `validation_service` | Independent DB snapshot → `clash_detection.validate` |
| `workflow_service` | Version lifecycle, revisions (clone), approve, publish, supersede, change notifications |
| `common` | `Outcome`, timing, `fail()` (rollback + separate failure record + audit + notify) |
| `import_service` | Templates, parse CSV/XLSX, row validation, server-side preview staging, transactional commit |
| `report_service` | 13 reports → PDF (ReportLab, "Page x of y") / XLSX / CSV; hall tickets |
| `dashboard_service` | Admin dashboard metrics and charts (live queries) |

## Schedule lifecycle
```
Session status (derived):  DRAFT ──► GENERATED ──► VALIDATED ──► APPROVED ──► PUBLISHED
Version status (stored):              GENERATED → VALIDATED → APPROVED → PUBLISHED → SUPERSEDED
```
* A version is saved only if validation passes (it is stored as VALIDATED). Failed runs leave a `GenerationRun` record and nothing else.
* **Approve** re-validates first, and **Publish** requires APPROVED plus re-validation. A partial unique index allows only one PUBLISHED version per session.
* Editing an APPROVED or PUBLISHED version clones it into **revision n+1**, so the published schedule stays visible to students until the new revision is published. Publishing supersedes the previous version and notifies only the students and faculty whose exams or duties changed.

## Security
| Area | Measures |
|---|---|
| Authentication | Werkzeug salted password hashes; lockout after N failed logins (configurable); session cleared on login; inactive users rejected |
| Authorization | Server-side RBAC on every blueprint; students/faculty only see their own, *published* data |
| CSRF | Flask-WTF `CSRFProtect` on every POST; logout is POST |
| XSS | Jinja2 autoescaping; JSON is passed to JS via `tojson`; Content-Security-Policy, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` |
| Cookies | `HttpOnly`, `SameSite=Lax`, `Secure` when `SESSION_COOKIE_SECURE=1`; 8 h session lifetime |
| Uploads | Extension allow-list (.csv/.xlsx), 8 MB `MAX_CONTENT_LENGTH`, parsed in memory, preview staged under a random token in `instance/uploads` (pruned after 24 h) |
| SQL | ORM / parameterised only |
| Redirects | Open-redirect protection (`is_safe_redirect`, `back_or`) |
| Audit | Logins, CRUD, imports, generation, moves, approvals, publications, user administration |

## Front end
* **Assets:** server-rendered pages. `static/css/ecas.css` is the design system; `static/js/ecas.js` holds the progressive enhancements.
* **Lists and forms:** sidebar, confirm dialogs, loading buttons, table filter, and the availability grid.
* **Timetable:** drag-and-drop with a live `/move-check` JSON pre-check.
* **Charts and graphs:** a conflict-graph force layout and Chart.js charts. Single-series charts use one hue; categorical colours come in a fixed order.
* **Seat plans:** seat search.
* **Offline vendoring:** Bootstrap, Bootstrap Icons and Chart.js are vendored under `static/vendor`, so the app works offline (e.g. an exam-cell LAN).
