# ECAS database schema

The database is **SQLite** by default (`instance/ecas.db`, `PRAGMA foreign_keys=ON` on every connection). PostgreSQL works via `DATABASE_URL`. There are 22 entity tables plus 3 association tables (25 in total). Integrity is enforced **in the database**, so a bug in application code cannot store a double-booked student, seat, room or invigilator.

## Entity overview
```
departments ─┬─< students >── registrations ──< subjects >── departments, semesters
             └─< faculty  >── faculty_subjects ──< subjects
semesters ───< students, subjects
users ── role ──► roles ; users.student_id ──► students | users.faculty_id ──► faculty  (at most one)
rooms

exam_sessions ─┬─< exam_slots
               ├─< examinations (one per subject per session; optional lock to a slot of the SAME session)
               ├─< faculty_availability (faculty × slot)
               ├── session_departments / session_semesters (scope)
               ├─< generation_runs (success and failure log, with reasons and validation report)
               └─< schedule_versions (revisions; status GENERATED→VALIDATED→APPROVED→PUBLISHED→SUPERSEDED)
                      └─< timetable_entries (exam → slot)
                             └─< room_allocations (exam, slot → room, count)
                                    ├─< seat_allocations (student → row, col, seat label)
                                    └─< invigilation_duties (faculty → position)
notifications ──► users ; announcements ; audit_logs ──► users
```

## Integrity rules worth knowing
| Rule | How it is enforced |
|---|---|
| One registration per student per subject | `UNIQUE(student_id, subject_id)` on `registrations` |
| A seat belongs to a real registration | composite FK `seat_allocations(student_id, subject_id)` → `registrations` |
| No student in two exams in one slot | `UNIQUE(version_id, slot_id, student_id)` on `seat_allocations` |
| One seat per student per exam | `UNIQUE(version_id, exam_id, student_id)` |
| No seat used twice | `UNIQUE(version_id, slot_id, room_id, row_no, col_no)` |
| One exam per room per slot | `UNIQUE(version_id, slot_id, room_id)` on `room_allocations` |
| Room never over-filled | `CHECK allocated_count <= seat_capacity` and `seat_capacity <= room_capacity`; rooms have `CHECK capacity <= num_rows * num_cols` |
| No faculty in two rooms in one slot | `UNIQUE(version_id, slot_id, faculty_id)` on `invigilation_duties` |
| Everything in a version belongs to the same session | composite FKs `(slot_id, session_id)`, `(exam_id, session_id)`, `(version_id, session_id)`, and chained `(id, version_id, exam_id, slot_id[, room_id])` FKs from seats and duties up to the timetable entry |
| A locked exam has a slot of its own session | `CHECK (NOT is_locked) OR locked_slot_id IS NOT NULL` + composite FK `(locked_slot_id, session_id)` |
| One published schedule per session | partial unique index `uq_one_published_per_session` on `schedule_versions(session_id) WHERE status = 'PUBLISHED'` |
| Valid enumerations / ranges | CHECK constraints on statuses, types, semesters 1–10, durations 30–360 min, duty limits, time order of slots |

Rules that need data from several tables (availability, duty limits, own-subject policy, daily limits, separation) are enforced by the generator and **re-verified** by the independent clash detector (see `algorithms.md`). A version that fails is never committed.

## Tables (generated from the SQLAlchemy metadata)

### `departments`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `code` | VARCHAR(10) | no | UNIQUE |
| `name` | VARCHAR(120) | no | UNIQUE |
| `is_active` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |
| `updated_at` | DATETIME | no |  |

### `roles`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `name` | VARCHAR(20) | no | UNIQUE |
| `description` | VARCHAR(120) | yes |  |

### `rooms`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `room_number` | VARCHAR(20) | no | UNIQUE |
| `building` | VARCHAR(60) | no |  |
| `floor` | INTEGER | no |  |
| `room_type` | VARCHAR(10) | no |  |
| `capacity` | INTEGER | no |  |
| `num_rows` | INTEGER | no |  |
| `num_cols` | INTEGER | no |  |
| `is_available` | BOOLEAN | no |  |
| `is_active` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |
| `updated_at` | DATETIME | no |  |

**Constraints**

* CHECK `ck_rooms_capacity_positive`: `capacity > 0`
* CHECK `ck_rooms_type_valid`: `room_type IN ('CLASSROOM','HALL','LAB','SEMINAR')`
* CHECK `ck_rooms_grid_positive`: `num_rows > 0 AND num_cols > 0`
* CHECK `ck_rooms_capacity_fits_grid`: `capacity <= num_rows * num_cols`

### `semesters`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `number` | INTEGER | no | UNIQUE |
| `name` | VARCHAR(40) | no |  |

**Constraints**

* CHECK `ck_semesters_number_range`: `number BETWEEN 1 AND 10`

### `faculty`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `faculty_code` | VARCHAR(20) | no | UNIQUE |
| `name` | VARCHAR(120) | no |  |
| `email` | VARCHAR(120) | yes | UNIQUE |
| `phone` | VARCHAR(20) | yes |  |
| `department_id` | INTEGER | no | FK → `departments.id` |
| `designation` | VARCHAR(60) | no |  |
| `max_duties` | INTEGER | no |  |
| `is_active` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |
| `updated_at` | DATETIME | no |  |

**Constraints**

* CHECK `ck_faculty_max_duties_range`: `max_duties >= 0 AND max_duties <= 100`

### `students`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `usn` | VARCHAR(20) | no | UNIQUE |
| `name` | VARCHAR(120) | no |  |
| `email` | VARCHAR(120) | yes | UNIQUE |
| `phone` | VARCHAR(20) | yes |  |
| `department_id` | INTEGER | no | FK → `departments.id` |
| `semester_id` | INTEGER | no | FK → `semesters.id` |
| `section` | VARCHAR(5) | no |  |
| `academic_year` | VARCHAR(9) | no |  |
| `status` | VARCHAR(12) | no |  |
| `created_at` | DATETIME | no |  |
| `updated_at` | DATETIME | no |  |

**Constraints**

* CHECK `ck_students_status_valid`: `status IN ('ACTIVE','INACTIVE','GRADUATED','SUSPENDED')`

### `subjects`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `code` | VARCHAR(20) | no | UNIQUE |
| `name` | VARCHAR(150) | no |  |
| `department_id` | INTEGER | no | FK → `departments.id` |
| `semester_id` | INTEGER | no | FK → `semesters.id` |
| `credits` | INTEGER | no |  |
| `exam_duration_min` | INTEGER | no |  |
| `subject_type` | VARCHAR(10) | no |  |
| `is_active` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |
| `updated_at` | DATETIME | no |  |

**Constraints**

* CHECK `ck_subjects_credits_range`: `credits BETWEEN 0 AND 10`
* CHECK `ck_subjects_type_valid`: `subject_type IN ('THEORY','LAB','ELECTIVE','PROJECT')`
* CHECK `ck_subjects_duration_range`: `exam_duration_min BETWEEN 30 AND 360`

### `faculty_subjects`

| Column | Type | Null | Notes |
|---|---|---|---|
| `faculty_id` | INTEGER | no | PK, FK → `faculty.id` (CASCADE) |
| `subject_id` | INTEGER | no | PK, FK → `subjects.id` (CASCADE) |

### `registrations`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `student_id` | INTEGER | no | FK → `students.id` (CASCADE), indexed |
| `subject_id` | INTEGER | no | FK → `subjects.id` (CASCADE), indexed |
| `registered_on` | DATETIME | no |  |

**Constraints**

* UNIQUE `uq_registration_student_subject` (student_id, subject_id)

### `users`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `username` | VARCHAR(40) | no | UNIQUE |
| `email` | VARCHAR(120) | yes |  |
| `full_name` | VARCHAR(120) | no |  |
| `password_hash` | VARCHAR(256) | no |  |
| `role_id` | INTEGER | no | FK → `roles.id` |
| `student_id` | INTEGER | yes | FK → `students.id` (CASCADE), UNIQUE |
| `faculty_id` | INTEGER | yes | FK → `faculty.id` (CASCADE), UNIQUE |
| `active` | BOOLEAN | no |  |
| `failed_logins` | INTEGER | no |  |
| `locked_until` | DATETIME | yes |  |
| `last_login_at` | DATETIME | yes |  |
| `created_at` | DATETIME | no |  |

**Constraints**

* CHECK `ck_users_single_profile`: `NOT (student_id IS NOT NULL AND faculty_id IS NOT NULL)`

### `audit_logs`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `user_id` | INTEGER | yes | FK → `users.id` (SET NULL), indexed |
| `username` | VARCHAR(40) | yes |  |
| `action` | VARCHAR(60) | no | indexed |
| `entity` | VARCHAR(40) | yes |  |
| `entity_id` | VARCHAR(40) | yes |  |
| `details` | TEXT | yes |  |
| `ip_address` | VARCHAR(45) | yes |  |
| `created_at` | DATETIME | no | indexed |

### `exam_sessions`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `name` | VARCHAR(150) | no | UNIQUE |
| `session_type` | VARCHAR(20) | no |  |
| `academic_year` | VARCHAR(9) | no |  |
| `start_date` | DATE | no |  |
| `end_date` | DATE | no |  |
| `strategy` | VARCHAR(10) | no |  |
| `max_exams_per_day` | INTEGER | no |  |
| `own_subject_policy` | VARCHAR(10) | no |  |
| `invigilator_rules_json` | TEXT | no |  |
| `seating_policy_json` | TEXT | no |  |
| `description` | TEXT | yes |  |
| `created_at` | DATETIME | no |  |
| `created_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |

**Constraints**

* CHECK `ck_exam_sessions_own_subject_valid`: `own_subject_policy IN ('allow','disallow')`
* CHECK `ck_exam_sessions_strategy_valid`: `strategy IN ('compact','spread')`
* CHECK `ck_exam_sessions_date_order`: `end_date >= start_date`
* CHECK `ck_exam_sessions_daily_limit_valid`: `max_exams_per_day >= 0`

### `notifications`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `user_id` | INTEGER | no | FK → `users.id` (CASCADE) |
| `title` | VARCHAR(150) | no |  |
| `message` | TEXT | no |  |
| `category` | VARCHAR(20) | no |  |
| `link` | VARCHAR(255) | yes |  |
| `is_read` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |

### `announcements`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `title` | VARCHAR(150) | no |  |
| `body` | TEXT | no |  |
| `audience` | VARCHAR(10) | no |  |
| `session_id` | INTEGER | yes | FK → `exam_sessions.id` (SET NULL) |
| `is_active` | BOOLEAN | no |  |
| `created_at` | DATETIME | no |  |
| `created_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |

**Constraints**

* CHECK `ck_announcements_audience_valid`: `audience IN ('all','student','faculty')`

### `exam_slots`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `session_id` | INTEGER | no | FK → `exam_sessions.id` (CASCADE), indexed |
| `exam_date` | DATE | no |  |
| `start_time` | TIME | no |  |
| `end_time` | TIME | no |  |
| `label` | VARCHAR(20) | no |  |

**Constraints**

* CHECK `ck_exam_slots_time_order`: `end_time > start_time`
* UNIQUE `uq_slot_session_start` (session_id, exam_date, start_time)
* UNIQUE `uq_slot_id_session` (id, session_id)

### `schedule_versions`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `session_id` | INTEGER | no | FK → `exam_sessions.id` (CASCADE), indexed |
| `version_no` | INTEGER | no |  |
| `status` | VARCHAR(12) | no |  |
| `strategy_requested` | VARCHAR(10) | yes |  |
| `strategy_used` | VARCHAR(10) | yes |  |
| `parent_version_id` | INTEGER | yes | FK → `schedule_versions.id` (SET NULL) |
| `change_summary` | VARCHAR(300) | yes |  |
| `validation_json` | TEXT | yes |  |
| `stats_json` | TEXT | yes |  |
| `created_at` | DATETIME | no |  |
| `created_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |
| `validated_at` | DATETIME | yes |  |
| `approved_at` | DATETIME | yes |  |
| `approved_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |
| `published_at` | DATETIME | yes |  |
| `published_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |

**Constraints**

* UNIQUE `uq_version_session_no` (session_id, version_no)
* CHECK `ck_schedule_versions_status_valid`: `status IN ('GENERATED','VALIDATED','APPROVED','PUBLISHED','SUPERSEDED')`
* UNIQUE `uq_version_id_session` (id, session_id)
* UNIQUE INDEX `uq_one_published_per_session` (session_id) WHERE `status = 'PUBLISHED'`

### `session_departments`

| Column | Type | Null | Notes |
|---|---|---|---|
| `session_id` | INTEGER | no | PK, FK → `exam_sessions.id` (CASCADE) |
| `department_id` | INTEGER | no | PK, FK → `departments.id` (CASCADE) |

### `session_semesters`

| Column | Type | Null | Notes |
|---|---|---|---|
| `session_id` | INTEGER | no | PK, FK → `exam_sessions.id` (CASCADE) |
| `semester_id` | INTEGER | no | PK, FK → `semesters.id` (CASCADE) |

### `examinations`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `session_id` | INTEGER | no | FK → `exam_sessions.id` (CASCADE), FK → `exam_slots.session_id`, indexed |
| `subject_id` | INTEGER | no | FK → `subjects.id` |
| `duration_min` | INTEGER | no |  |
| `is_locked` | BOOLEAN | no |  |
| `locked_slot_id` | INTEGER | yes | FK → `exam_slots.id` |

**Constraints**

* CHECK `ck_examinations_duration_range`: `duration_min BETWEEN 30 AND 360`
* UNIQUE `uq_exam_id_session` (id, session_id)
* composite FK (locked_slot_id, session_id) → `exam_slots` (id, session_id)
* CHECK `ck_examinations_lock_has_slot`: `(NOT is_locked) OR (locked_slot_id IS NOT NULL)`
* UNIQUE `uq_exam_id_subject` (id, subject_id)
* UNIQUE `uq_exam_session_subject` (session_id, subject_id)

### `faculty_availability`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `faculty_id` | INTEGER | no | FK → `faculty.id` (CASCADE), indexed |
| `slot_id` | INTEGER | no | FK → `exam_slots.id` (CASCADE), indexed |
| `is_available` | BOOLEAN | no |  |
| `reason` | VARCHAR(150) | yes |  |

**Constraints**

* UNIQUE `uq_availability_faculty_slot` (faculty_id, slot_id)

### `generation_runs`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `session_id` | INTEGER | no | FK → `exam_sessions.id` (CASCADE), indexed |
| `run_type` | VARCHAR(30) | no |  |
| `success` | BOOLEAN | no |  |
| `strategy_requested` | VARCHAR(10) | yes |  |
| `strategy_used` | VARCHAR(10) | yes |  |
| `message` | VARCHAR(500) | yes |  |
| `report_json` | TEXT | yes |  |
| `version_id` | INTEGER | yes | FK → `schedule_versions.id` (SET NULL) |
| `duration_ms` | INTEGER | yes |  |
| `created_at` | DATETIME | no |  |
| `created_by_id` | INTEGER | yes | FK → `users.id` (SET NULL) |

### `timetable_entries`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `version_id` | INTEGER | no | FK → `schedule_versions.id` (CASCADE) |
| `session_id` | INTEGER | no | FK → `exam_slots.session_id` (CASCADE), FK → `examinations.session_id` (CASCADE), FK → `schedule_versions.session_id` (CASCADE) |
| `exam_id` | INTEGER | no | FK → `examinations.id` (CASCADE) |
| `slot_id` | INTEGER | no | FK → `exam_slots.id` (CASCADE) |
| `is_locked` | BOOLEAN | no |  |

**Constraints**

* composite FK (version_id, session_id) → `schedule_versions` (id, session_id)
* UNIQUE `uq_entry_composite` (id, version_id, exam_id, slot_id)
* UNIQUE `uq_entry_version_exam` (version_id, exam_id)
* composite FK (slot_id, session_id) → `exam_slots` (id, session_id)
* composite FK (exam_id, session_id) → `examinations` (id, session_id)

### `room_allocations`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `version_id` | INTEGER | no | FK → `timetable_entries.version_id` (CASCADE), indexed |
| `entry_id` | INTEGER | no | FK → `timetable_entries.id` (CASCADE) |
| `exam_id` | INTEGER | no | FK → `timetable_entries.exam_id` (CASCADE) |
| `slot_id` | INTEGER | no | FK → `timetable_entries.slot_id` (CASCADE) |
| `room_id` | INTEGER | no | FK → `rooms.id` |
| `allocated_count` | INTEGER | no |  |
| `seat_capacity` | INTEGER | no |  |
| `room_capacity` | INTEGER | no |  |
| `gap_relaxed` | BOOLEAN | no |  |

**Constraints**

* CHECK `ck_room_allocations_count_within_capacity`: `allocated_count <= seat_capacity`
* UNIQUE `uq_room_alloc_slot_composite` (id, version_id, slot_id)
* CHECK `ck_room_allocations_effective_within_physical`: `seat_capacity <= room_capacity`
* composite FK (entry_id, version_id, exam_id, slot_id) → `timetable_entries` (id, version_id, exam_id, slot_id)
* CHECK `ck_room_allocations_count_positive`: `allocated_count > 0`
* UNIQUE `uq_room_alloc_composite` (id, version_id, exam_id, slot_id, room_id)
* UNIQUE `uq_room_alloc_version_slot_room` (version_id, slot_id, room_id)

### `invigilation_duties`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `version_id` | INTEGER | no | FK → `room_allocations.version_id` (CASCADE) |
| `room_allocation_id` | INTEGER | no | FK → `room_allocations.id` (CASCADE) |
| `slot_id` | INTEGER | no | FK → `room_allocations.slot_id` (CASCADE) |
| `faculty_id` | INTEGER | no | FK → `faculty.id` |
| `position_no` | INTEGER | no |  |
| `is_locked` | BOOLEAN | no |  |

**Constraints**

* UNIQUE `uq_duty_version_position` (version_id, room_allocation_id, position_no)
* composite FK (room_allocation_id, version_id, slot_id) → `room_allocations` (id, version_id, slot_id)
* CHECK `ck_invigilation_duties_position_positive`: `position_no >= 1`
* UNIQUE `uq_duty_version_slot_faculty` (version_id, slot_id, faculty_id)

### `seat_allocations`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | INTEGER | no | PK |
| `version_id` | INTEGER | no | FK → `room_allocations.version_id` (CASCADE) |
| `room_allocation_id` | INTEGER | no | FK → `room_allocations.id` (CASCADE), indexed |
| `exam_id` | INTEGER | no | FK → `room_allocations.exam_id` (CASCADE), FK → `examinations.id` |
| `subject_id` | INTEGER | no | FK → `examinations.subject_id`, FK → `registrations.subject_id` (CASCADE) |
| `slot_id` | INTEGER | no | FK → `room_allocations.slot_id` (CASCADE) |
| `room_id` | INTEGER | no | FK → `room_allocations.room_id` (CASCADE) |
| `student_id` | INTEGER | no | FK → `registrations.student_id` (CASCADE), FK → `students.id` (CASCADE) |
| `row_no` | INTEGER | no |  |
| `col_no` | INTEGER | no |  |
| `seat_no` | INTEGER | no |  |
| `seat_label` | VARCHAR(12) | no |  |

**Constraints**

* CHECK `ck_seat_allocations_position_positive`: `row_no >= 1 AND col_no >= 1 AND seat_no >= 1`
* composite FK (room_allocation_id, version_id, exam_id, slot_id, room_id) → `room_allocations` (id, version_id, exam_id, slot_id, room_id)
* composite FK (student_id, subject_id) → `registrations` (student_id, subject_id)
* UNIQUE `uq_seat_version_exam_student` (version_id, exam_id, student_id)
* composite FK (exam_id, subject_id) → `examinations` (id, subject_id)
* UNIQUE `uq_seat_version_slot_student` (version_id, slot_id, student_id)
* UNIQUE `uq_seat_version_position` (version_id, slot_id, room_id, row_no, col_no)
