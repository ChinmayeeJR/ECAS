# ECAS full test dataset (fictional)

A complete, realistic dataset for testing ECAS at college scale. Every name, USN, email address and phone number is
made up: the college code is `1EC` and all emails use `example.edu`, a domain reserved for examples.

Regenerate it (the output is the same every time) with:

```
.venv\Scripts\python sample_data\generate_test_dataset.py --build-db
```

## What is in it

| File | Rows | Contents |
|---|---|---|
| `0_departments_and_semesters.csv` | 11 | For reference only. Departments and semesters have no import, so create these by hand. |
| `1_subjects.csv` | 138 | 5 subjects per department per semester, plus electives. All are THEORY or ELECTIVE, so each one has a written exam. |
| `2_students.csv` | 2,800 | 100 students per department per year, in sections A and B (50 each). |
| `3_faculty.csv` | 126 | 18 per department: 2 Professors, 4 Associate Professors and 12 Assistant Professors. Every subject has at least one teacher. |
| `4_registrations.csv` | 13,300 | Which student takes which subject. |
| `5_rooms.csv` | 44 | 40 classrooms (40–60 seats), 2 seminar halls (90 seats) and 2 examination halls (150 seats). |

- **Departments:** CS, IS, AI, EC, EE, ME and CV. These are the same codes as the real BIET setup.
- **Years and semesters:** this is the odd term of academic year 2026-27.

| Year | Semester | USN pattern |
|---|---|---|
| 1 | 1 | `1EC26CS001` |
| 2 | 3 | `1EC25CS001` |
| 3 | 5 | `1EC24CS001` |
| 4 | 7 | `1EC23CS001` |

**Electives, which test cross-department clash detection:**
- **Semester 5:** each student also takes one open elective (OE51–OE55) offered by a *different* department. Each of these exams therefore mixes students from four departments.
- **Semester 7:** each student takes one of their department's two professional electives (e.g. CS74 or CS75).

**Duty limits:** Professors 4, Associate Professors 6, Assistant Professors 8.

## Using it

### Option A: the ready-made test database (recommended)

`--build-db` creates `instance\ecas_test.db`, a separate database with everything already imported. Your real
database `instance\ecas.db` is never touched.

To run ECAS on the test database (PowerShell):

```
$env:DATABASE_URL = "sqlite:///C:/Users/CHINMAYEE JR/OneDrive/Desktop/Ecasclaude/instance/ecas_test.db"
.venv\Scripts\python run.py
```

To go back to the real database, close that terminal and start ECAS from a new one as usual.

| Who | Username | Password |
|---|---|---|
| Exam cell | `admin` | `Admin@123` |
| Faculty | e.g. `CSF01`, `ECF05` | `Welcome@123` |
| Student | e.g. `1EC24CS001` | `Welcome@123` |

### Option B: test the Bulk import screens yourself

Start from an empty database. Create the 7 departments and the 4 semesters listed in
`0_departments_and_semesters.csv`, then upload the files in number order (1 → 5) through Admin → Bulk import.

## A suggested exam session to try

- **Session:** all 7 departments and all 4 semesters, strategy "spread", 1 exam per student per day.
- **Slots:** a forenoon (FN 09:30–12:30) and afternoon (AN 14:00–17:00) slot on each working day.

Already verified on a copy of the test database, with 10% of faculty marked unavailable at random:

| Exam window | Result |
|---|---|
| 12 working days (24 slots) | All 138 exams scheduled in about 1 s. 409 room allocations, 13,300 seats and 553 invigilation duties (4–5 per faculty member). Validation found 0 violations. Approve and publish both succeeded. |
| 8 working days | Also schedules with 0 violations. |
| 6 working days | Correctly refused ("12 exam(s) could not be placed"). Rooms run out, and nothing is saved. |
