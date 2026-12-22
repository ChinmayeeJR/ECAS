"""Bulk CSV / Excel import with preview, row-level validation and transactional commit.

Flow: upload -> parse -> validate every row (columns, types, duplicates in file and in DB,
foreign keys) -> preview stored server-side under a random token -> confirm ->
re-validate against the current DB -> insert in ONE transaction. In ``all_or_nothing``
mode any invalid row aborts the whole import (rollback); in ``skip_invalid`` mode only
valid rows are inserted and the rest are reported.
"""
import csv
import io
import json
import os
import re
import secrets
import time

from flask import current_app
from openpyxl import Workbook, load_workbook

from ..extensions import db
from ..models import (
    ROOM_TYPES, STUDENT_STATUSES, SUBJECT_TYPES, Department, Faculty, Registration, Role, Room, Semester, Student,
    Subject, User,
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ENTITIES = {
    "students": {
        "label": "Students",
        "columns": ["usn", "name", "email", "phone", "department_code", "semester", "section", "academic_year",
                    "status"],
        "required": ["usn", "name", "department_code", "semester", "academic_year"],
        "sample": [["1EC23CS001", "Asha Rao", "asha@example.edu", "9876500001", "CSE", "3", "A", "2026-27", "ACTIVE"]],
    },
    "faculty": {
        "label": "Faculty",
        "columns": ["faculty_code", "name", "email", "phone", "department_code", "designation", "max_duties",
                    "subjects"],
        "required": ["faculty_code", "name", "department_code"],
        "sample": [["FAC101", "Dr. Kiran Shetty", "kiran@example.edu", "9876511111", "CSE", "Associate Professor",
                    "6", "CS301;CS302"]],
    },
    "subjects": {
        "label": "Subjects",
        "columns": ["code", "name", "department_code", "semester", "credits", "exam_duration_min", "subject_type"],
        "required": ["code", "name", "department_code", "semester"],
        "sample": [["CS301", "Data Structures", "CSE", "3", "4", "180", "THEORY"]],
    },
    "registrations": {
        "label": "Student-subject registrations",
        "columns": ["usn", "subject_code"],
        "required": ["usn", "subject_code"],
        "sample": [["1EC23CS001", "CS301"]],
    },
    "faculty_subjects": {
        "label": "Faculty-subject mappings",
        "columns": ["faculty_code", "subject_code"],
        "required": ["faculty_code", "subject_code"],
        "sample": [["FAC101", "CS301"]],
    },
    "rooms": {
        "label": "Rooms",
        "columns": ["room_number", "building", "floor", "room_type", "capacity", "num_rows", "num_cols"],
        "required": ["room_number", "building", "capacity", "num_rows", "num_cols"],
        "sample": [["A-101", "Main Block", "1", "CLASSROOM", "60", "6", "10"]],
    },
}


class ImportErrorBadFile(Exception):
    pass


# --------------------------------------------------------------------------- files
def template_bytes(entity, fmt):
    spec = ENTITIES[entity]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(spec["columns"])
        w.writerows(spec["sample"])
        return buf.getvalue().encode("utf-8-sig"), "text/csv"
    wb = Workbook()
    ws = wb.active
    ws.title = entity
    ws.append(spec["columns"])
    for row in spec["sample"]:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def parse_upload(filename, data):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in current_app.config["ALLOWED_IMPORT_EXTENSIONS"]:
        raise ImportErrorBadFile("Only .csv and .xlsx files are accepted.")
    if ext == "csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ImportErrorBadFile("CSV must be UTF-8 encoded.")
        rows = list(csv.reader(io.StringIO(text)))
    else:
        if not data.startswith(b"PK"):
            raise ImportErrorBadFile("File is not a valid .xlsx workbook.")
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise ImportErrorBadFile("Could not read the Excel workbook.")
        ws = wb.worksheets[0]
        rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
        wb.close()
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        raise ImportErrorBadFile("The file is empty.")
    header = [str(h).strip().lower().replace(" ", "_") for h in rows[0]]
    records = []
    for r in rows[1:]:
        r = list(r) + [""] * (len(header) - len(r))
        records.append({header[i]: str(r[i]).strip() for i in range(len(header)) if header[i]})
    return header, records


def _int(v, name, errors, lo=None, hi=None, default=None):
    if v in ("", None):
        if default is not None:
            return default
        errors.append(f"{name} is required")
        return None
    try:
        n = int(float(v))
    except ValueError:
        errors.append(f"{name} must be a number")
        return None
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        errors.append(f"{name} must be between {lo} and {hi}")
    return n


# --------------------------------------------------------------------------- validation
def validate_rows(entity, header, records):
    spec = ENTITIES[entity]
    missing_cols = [c for c in spec["required"] if c not in header]
    if missing_cols:
        return {"fatal": f"Missing required column(s): {', '.join(missing_cols)}", "rows": []}
    depts = {d.code.upper(): d.id for d in Department.query.all()}
    sems = {s.number: s.id for s in Semester.query.all()}
    out, seen = [], set()

    if entity == "students":
        existing = {u for (u,) in db.session.query(Student.usn)}
        emails = {e for (e,) in db.session.query(Student.email) if e}
    elif entity == "faculty":
        existing = {u for (u,) in db.session.query(Faculty.faculty_code)}
        emails = {e for (e,) in db.session.query(Faculty.email) if e}
    elif entity == "subjects":
        existing = {u for (u,) in db.session.query(Subject.code)}
    elif entity == "rooms":
        existing = {u for (u,) in db.session.query(Room.room_number)}
    if entity in ("registrations", "faculty_subjects", "faculty"):
        subjects = {c: i for i, c in db.session.query(Subject.id, Subject.code)}
    if entity == "registrations":
        students = {u: i for i, u in db.session.query(Student.id, Student.usn)}
        existing = {(s, j) for s, j in db.session.query(Registration.student_id, Registration.subject_id)}
    if entity == "faculty_subjects":
        facs = {c: f for f, c in db.session.query(Faculty.id, Faculty.faculty_code)}
        from ..models import faculty_subjects as fs
        existing = {(a, b) for a, b in db.session.execute(db.select(fs.c.faculty_id, fs.c.subject_id))}

    for n, rec in enumerate(records, start=2):
        errors = []
        clean = {}
        for c in spec["required"]:
            if not rec.get(c):
                errors.append(f"{c} is required")
        if entity == "students":
            usn = rec.get("usn", "").upper()
            clean = {"usn": usn, "name": rec.get("name", ""), "email": rec.get("email") or None,
                     "phone": rec.get("phone") or None, "section": (rec.get("section") or "A").upper()[:5],
                     "academic_year": rec.get("academic_year", ""), "status": (rec.get("status") or "ACTIVE").upper()}
            if usn in existing:
                errors.append(f"USN {usn} already exists")
            if usn in seen:
                errors.append(f"duplicate USN {usn} in file")
            seen.add(usn)
            if clean["email"] and not EMAIL_RE.match(clean["email"]):
                errors.append("invalid email")
            elif clean["email"] and clean["email"] in emails:
                errors.append("email already used")
            if clean["email"]:
                emails.add(clean["email"])
            clean["department_id"] = depts.get(rec.get("department_code", "").upper())
            if rec.get("department_code") and not clean["department_id"]:
                errors.append(f"unknown department {rec.get('department_code')}")
            sem = _int(rec.get("semester"), "semester", errors, 1, 10)
            clean["semester_id"] = sems.get(sem)
            if sem and not clean["semester_id"]:
                errors.append(f"semester {sem} not configured")
            if clean["status"] not in STUDENT_STATUSES:
                errors.append(f"status must be one of {', '.join(STUDENT_STATUSES)}")
        elif entity == "faculty":
            code = rec.get("faculty_code", "").upper()
            clean = {"faculty_code": code, "name": rec.get("name", ""), "email": rec.get("email") or None,
                     "phone": rec.get("phone") or None, "designation": rec.get("designation") or "Assistant Professor"}
            if code in existing:
                errors.append(f"faculty {code} already exists")
            if code in seen:
                errors.append(f"duplicate faculty code {code} in file")
            seen.add(code)
            if clean["email"] and not EMAIL_RE.match(clean["email"]):
                errors.append("invalid email")
            elif clean["email"] and clean["email"] in emails:
                errors.append("email already used")
            if clean["email"]:
                emails.add(clean["email"])
            clean["department_id"] = depts.get(rec.get("department_code", "").upper())
            if rec.get("department_code") and not clean["department_id"]:
                errors.append(f"unknown department {rec.get('department_code')}")
            clean["max_duties"] = _int(rec.get("max_duties"), "max_duties", errors, 0, 100, default=6)
            codes = [c.strip().upper() for c in re.split(r"[;,|]", rec.get("subjects", "")) if c.strip()]
            unknown = [c for c in codes if c not in subjects]
            if unknown:
                errors.append(f"unknown subject(s) {', '.join(unknown)}")
            clean["subject_ids"] = [subjects[c] for c in codes if c in subjects]
        elif entity == "subjects":
            code = rec.get("code", "").upper()
            clean = {"code": code, "name": rec.get("name", ""),
                     "subject_type": (rec.get("subject_type") or "THEORY").upper()}
            if code in existing:
                errors.append(f"subject {code} already exists")
            if code in seen:
                errors.append(f"duplicate subject {code} in file")
            seen.add(code)
            clean["department_id"] = depts.get(rec.get("department_code", "").upper())
            if rec.get("department_code") and not clean["department_id"]:
                errors.append(f"unknown department {rec.get('department_code')}")
            sem = _int(rec.get("semester"), "semester", errors, 1, 10)
            clean["semester_id"] = sems.get(sem)
            if sem and not clean["semester_id"]:
                errors.append(f"semester {sem} not configured")
            clean["credits"] = _int(rec.get("credits"), "credits", errors, 0, 10, default=4)
            clean["exam_duration_min"] = _int(rec.get("exam_duration_min"), "exam_duration_min", errors, 30, 360,
                                              default=180)
            if clean["subject_type"] not in SUBJECT_TYPES:
                errors.append(f"subject_type must be one of {', '.join(SUBJECT_TYPES)}")
        elif entity == "registrations":
            usn, code = rec.get("usn", "").upper(), rec.get("subject_code", "").upper()
            sid, subj = students.get(usn), subjects.get(code)
            if usn and sid is None:
                errors.append(f"unknown student {usn}")
            if code and subj is None:
                errors.append(f"unknown subject {code}")
            if sid and subj:
                if (sid, subj) in existing:
                    errors.append("registration already exists")
                if (sid, subj) in seen:
                    errors.append("duplicate registration in file")
                seen.add((sid, subj))
            clean = {"student_id": sid, "subject_id": subj, "usn": usn, "subject_code": code}
        elif entity == "faculty_subjects":
            fcode, code = rec.get("faculty_code", "").upper(), rec.get("subject_code", "").upper()
            fid, subj = facs.get(fcode), subjects.get(code)
            if fcode and fid is None:
                errors.append(f"unknown faculty {fcode}")
            if code and subj is None:
                errors.append(f"unknown subject {code}")
            if fid and subj:
                if (fid, subj) in existing:
                    errors.append("mapping already exists")
                if (fid, subj) in seen:
                    errors.append("duplicate mapping in file")
                seen.add((fid, subj))
            clean = {"faculty_id": fid, "subject_id": subj, "faculty_code": fcode, "subject_code": code}
        elif entity == "rooms":
            num = rec.get("room_number", "").upper()
            clean = {"room_number": num, "building": rec.get("building", ""),
                     "room_type": (rec.get("room_type") or "CLASSROOM").upper()}
            if num in existing:
                errors.append(f"room {num} already exists")
            if num in seen:
                errors.append(f"duplicate room {num} in file")
            seen.add(num)
            clean["floor"] = _int(rec.get("floor"), "floor", errors, -2, 50, default=0)
            clean["capacity"] = _int(rec.get("capacity"), "capacity", errors, 1, 2000)
            clean["num_rows"] = _int(rec.get("num_rows"), "num_rows", errors, 1, 100)
            clean["num_cols"] = _int(rec.get("num_cols"), "num_cols", errors, 1, 100)
            if all(isinstance(clean.get(k), int) for k in ("capacity", "num_rows", "num_cols")) and \
                    clean["capacity"] > clean["num_rows"] * clean["num_cols"]:
                errors.append("capacity exceeds rows x columns")
            if clean["room_type"] not in ROOM_TYPES:
                errors.append(f"room_type must be one of {', '.join(ROOM_TYPES)}")
        out.append({"line": n, "raw": rec, "clean": clean, "errors": errors})
    return {"fatal": None, "rows": out}


# --------------------------------------------------------------------------- staging
STAGE_TTL_SECONDS = 24 * 3600


def prune_stages(max_age=STAGE_TTL_SECONDS):
    """Delete abandoned import previews older than ``max_age`` seconds."""
    folder = current_app.config["UPLOAD_FOLDER"]
    cutoff = time.time() - max_age
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.startswith("import_") and name.endswith(".json") and os.path.getmtime(path) < cutoff:
            try:
                os.remove(path)
            except OSError:
                pass


def stage(entity, filename, header, records):
    prune_stages()
    token = secrets.token_urlsafe(16)
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], f"import_{token}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"entity": entity, "filename": filename, "header": header, "records": records}, fh)
    return token


def load_stage(token):
    if not re.fullmatch(r"[A-Za-z0-9_\-]{10,64}", token or ""):
        return None
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], f"import_{token}.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def drop_stage(token):
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], f"import_{token}.json")
    if os.path.exists(path):
        os.remove(path)


# --------------------------------------------------------------------------- commit
def commit_import(entity, header, records, mode="all_or_nothing", default_password="Welcome@123"):
    """Re-validate and insert in one transaction. Returns summary dict."""
    result = validate_rows(entity, header, records)
    if result["fatal"]:
        return {"ok": False, "message": result["fatal"], "inserted": 0, "failed": len(records), "errors": []}
    rows = result["rows"]
    bad = [r for r in rows if r["errors"]]
    if bad and mode == "all_or_nothing":
        return {"ok": False, "message": f"{len(bad)} invalid row(s): nothing was imported (all-or-nothing).",
                "inserted": 0, "failed": len(bad), "errors": bad[:200]}
    good = [r["clean"] for r in rows if not r["errors"]]
    try:
        inserted = _insert(entity, good, default_password)
        db.session.commit()
    except Exception as exc:  # any DB error -> complete rollback
        db.session.rollback()
        return {"ok": False, "message": f"Import rolled back: {exc.__class__.__name__}: {str(exc)[:200]}",
                "inserted": 0, "failed": len(rows), "errors": []}
    return {"ok": True, "message": f"Imported {inserted} {ENTITIES[entity]['label'].lower()}"
                                   + (f"; skipped {len(bad)} invalid row(s)." if bad else "."),
            "inserted": inserted, "failed": len(bad), "errors": bad[:200]}


def _insert(entity, good, default_password):
    from werkzeug.security import generate_password_hash
    if entity == "students":
        role = Role.query.filter_by(name="student").one()
        pw_hash = generate_password_hash(default_password)  # one hash shared; users must change it
        for c in good:
            s = Student(usn=c["usn"], name=c["name"], email=c["email"], phone=c["phone"],
                        department_id=c["department_id"], semester_id=c["semester_id"], section=c["section"],
                        academic_year=c["academic_year"], status=c["status"])
            db.session.add(s)
            db.session.flush()
            db.session.add(User(username=c["usn"], email=c["email"], full_name=c["name"], password_hash=pw_hash,
                                role_id=role.id, student_id=s.id))
    elif entity == "faculty":
        role = Role.query.filter_by(name="faculty").one()
        pw_hash = generate_password_hash(default_password)
        for c in good:
            f = Faculty(faculty_code=c["faculty_code"], name=c["name"], email=c["email"], phone=c["phone"],
                        department_id=c["department_id"], designation=c["designation"], max_duties=c["max_duties"])
            if c["subject_ids"]:
                f.subjects = Subject.query.filter(Subject.id.in_(c["subject_ids"])).all()
            db.session.add(f)
            db.session.flush()
            db.session.add(User(username=c["faculty_code"], email=c["email"], full_name=c["name"],
                                password_hash=pw_hash, role_id=role.id, faculty_id=f.id))
    elif entity == "subjects":
        db.session.add_all([Subject(**c) for c in good])
    elif entity == "registrations":
        if good:
            db.session.execute(db.insert(Registration),
                               [{"student_id": c["student_id"], "subject_id": c["subject_id"]} for c in good])
    elif entity == "faculty_subjects":
        from ..models import faculty_subjects as fs
        if good:
            db.session.execute(fs.insert(), [{"faculty_id": c["faculty_id"], "subject_id": c["subject_id"]}
                                             for c in good])
    elif entity == "rooms":
        db.session.add_all([Room(**c) for c in good])
    db.session.flush()
    return len(good)
