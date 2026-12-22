"""Bulk import (preview, row errors, all-or-nothing rollback) and web flows through HTTP."""
import io

from app.extensions import db
from app.models import Department, Room, Student, User
from tests.conftest import login

GOOD = ("usn,name,email,phone,department_code,semester,section,academic_year,status\n"
        "1EC26CS101,Test One,t1@x.edu,999,CSE,3,A,2026-27,ACTIVE\n"
        "1EC26CS102,Test Two,t2@x.edu,999,ECE,5,B,2026-27,ACTIVE\n")
BAD = GOOD + ("1EC26CS101,Duplicate,t3@x.edu,1,CSE,3,A,2026-27,ACTIVE\n"
              "1EC26CS104,Bad Dept,t4@x.edu,1,XYZ,3,A,2026-27,ACTIVE\n"
              "1EC25CS001,Existing,t5@x.edu,1,CSE,3,A,2026-27,ACTIVE\n")


def upload(client, entity, content, name="f.csv"):
    r = client.post("/admin/import/upload", data={"entity": entity, "file": (io.BytesIO(content.encode()), name)},
                    content_type="multipart/form-data")
    assert r.status_code == 302, r.data[:300]
    return r.headers["Location"].rsplit("/", 1)[-1]


def test_import_preview_and_commit(client):
    login(client, "admin", "Admin@123")
    token = upload(client, "students", GOOD)
    page = client.get(f"/admin/import/preview/{token}").data
    assert b"Valid rows" in page
    r = client.post(f"/admin/import/commit/{token}", data={"mode": "all_or_nothing"})
    assert r.status_code == 200 and b"Import committed" in r.data
    assert Student.query.filter(Student.usn.in_(["1EC26CS101", "1EC26CS102"])).count() == 2
    assert User.query.filter_by(username="1EC26CS101").one().student.usn == "1EC26CS101"


def test_import_row_errors_and_all_or_nothing_rollback(client):
    login(client, "admin", "Admin@123")
    token = upload(client, "students", BAD)
    page = client.get(f"/admin/import/preview/{token}").data.decode()
    assert "duplicate USN 1EC26CS101 in file" in page
    assert "unknown department XYZ" in page
    assert "USN 1EC25CS001 already exists" in page
    before = Student.query.count()
    r = client.post(f"/admin/import/commit/{token}", data={"mode": "all_or_nothing"})
    assert b"rolled back" in r.data
    assert Student.query.count() == before
    r = client.post(f"/admin/import/commit/{token}", data={"mode": "skip_invalid"})
    assert Student.query.count() == before + 2


def test_import_missing_columns_and_bad_file(client):
    login(client, "admin", "Admin@123")
    token = upload(client, "rooms", "room_number,building\nX-1,Main\n")
    assert b"Missing required column" in client.get(f"/admin/import/preview/{token}").data
    r = client.post("/admin/import/upload", data={"entity": "rooms", "file": (io.BytesIO(b"x"), "evil.exe")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert b"Only .csv and .xlsx" in r.data


def test_import_excel_rooms(client):
    from openpyxl import Workbook
    login(client, "admin", "Admin@123")
    wb = Workbook()
    ws = wb.active
    ws.append(["room_number", "building", "floor", "room_type", "capacity", "num_rows", "num_cols"])
    ws.append(["D-101", "New Block", 1, "CLASSROOM", 40, 5, 8])
    ws.append(["D-102", "New Block", 1, "CLASSROOM", 90, 5, 8])  # capacity > grid
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/admin/import/upload", data={"entity": "rooms", "file": (io.BytesIO(buf.getvalue()), "r.xlsx")},
                    content_type="multipart/form-data")
    token = r.headers["Location"].rsplit("/", 1)[-1]
    assert b"capacity exceeds rows x columns" in client.get(f"/admin/import/preview/{token}").data
    client.post(f"/admin/import/commit/{token}", data={"mode": "skip_invalid"})
    assert Room.query.filter_by(room_number="D-101").count() == 1 and Room.query.filter_by(room_number="D-102").count() == 0


def test_crud_validation_and_unique(client):
    login(client, "admin", "Admin@123")
    r = client.post("/admin/data/departments/new", data={"code": "CSE", "name": "Duplicate"})
    assert b"already exists" in r.data
    r = client.post("/admin/data/rooms/new", data={"room_number": "Z1", "building": "B", "floor": "0", "room_type": "CLASSROOM",
                                                   "capacity": "100", "num_rows": "2", "num_cols": "2"})
    assert b"Capacity cannot exceed" in r.data
    r = client.post("/admin/data/departments/new", data={"code": "civ", "name": "Civil Engineering", "is_active": "on"})
    assert r.status_code == 302 and Department.query.filter_by(code="CIV").one()


def test_full_web_flow_generate_approve_publish(client, s1):
    login(client, "admin", "Admin@123")
    r = client.post(f"/admin/sessions/{s1.id}/generate", data={"strategy": "spread"})
    assert r.status_code == 302 and "/admin/versions/" in r.headers["Location"]
    vid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert client.post(f"/admin/versions/{vid}/approve").status_code == 302
    assert client.post(f"/admin/versions/{vid}/publish").status_code == 302
    login(client, "1EC25CS001", "Student@123")
    page = client.get("/student/timetable").data
    assert b"MA301" in page and b"CS31" in page
    assert client.get("/student/hall-ticket.pdf").data[:4] == b"%PDF"
    login(client, "CSF01", "Faculty@123")
    assert client.get("/faculty/duties").status_code == 200


def test_session_creation_and_slot_overlap(client):
    login(client, "admin", "Admin@123")
    r = client.post("/admin/sessions/new", data={"name": "IA1 Test", "session_type": "INTERNAL", "academic_year": "2026-27",
                                                 "start_date": "2027-04-01", "end_date": "2027-04-03",
                                                 "departments": ["1"], "semesters": ["3"]})
    assert r.status_code == 302
    from app.models import ExamSession
    s = ExamSession.query.filter_by(name="IA1 Test").one()
    assert len(s.examinations) > 0  # synced from subjects
    client.post(f"/admin/sessions/{s.id}/slots", data={"exam_date": "2027-04-01", "start_time": "10:00", "end_time": "12:00"})
    r = client.post(f"/admin/sessions/{s.id}/slots", data={"exam_date": "2027-04-01", "start_time": "11:00", "end_time": "13:00"},
                    follow_redirects=True)
    assert b"overlaps" in r.data
    db.session.refresh(s)
    assert len(s.slots) == 1


def test_shipped_sample_files_behave_as_documented(client):
    import os
    base = os.path.join(os.path.dirname(os.path.dirname(__file__)), "sample_data")

    def send(entity, name):
        with open(os.path.join(base, name), encoding="utf-8") as fh:
            return upload(client, entity, fh.read(), name)

    login(client, "admin", "Admin@123")
    token = send("students", "students_with_errors.csv")
    page = client.get(f"/admin/import/preview/{token}").data.decode()
    for msg in ("duplicate USN 1EC26CS301 in file", "unknown department CIV", "USN 1EC25CS001 already exists",
                "usn is required"):
        assert msg in page, msg
    for name, entity in (("students_valid.csv", "students"), ("registrations.csv", "registrations"),
                         ("faculty.csv", "faculty"), ("rooms.csv", "rooms")):
        r = client.post(f"/admin/import/commit/{send(entity, name)}", data={"mode": "all_or_nothing"})
        assert b"Import committed" in r.data, name
    assert Student.query.filter(Student.usn.like("1EC26%")).count() == 5
    assert Room.query.filter(Room.room_number.like("D-%")).count() == 3
