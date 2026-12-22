"""Authentication, authorisation, CSRF and data isolation."""
import pytest

from app import create_app
from app.extensions import db
from config import TestConfig
from tests.conftest import login


def test_unauthenticated_redirects_to_login(client):
    for url in ("/admin/", "/faculty/", "/student/", "/profile", "/admin/data/students"):
        r = client.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_invalid_login(client):
    r = login(client, "admin", "wrong-password")
    assert r.status_code == 401
    assert b"Invalid username or password" in r.data
    r = login(client, "nobody", "x")
    assert r.status_code == 401


def test_lockout_after_failed_attempts(client):
    for _ in range(3):  # TestConfig.MAX_FAILED_LOGINS = 3
        login(client, "admin", "bad")
    r = login(client, "admin", "Admin@123")
    assert r.status_code == 429


@pytest.mark.parametrize("url", ["/admin/", "/admin/data/students", "/admin/sessions", "/admin/reports",
                                 "/admin/users", "/admin/audit", "/admin/import"])
def test_student_and_faculty_cannot_reach_admin(client, url):
    login(client, "1EC25CS001", "Student@123")
    assert client.get(url).status_code == 403
    login(client, "CSF01", "Faculty@123")
    assert client.get(url).status_code == 403


def test_admin_post_routes_forbidden_for_students(client, s1):
    login(client, "1EC25CS001", "Student@123")
    assert client.post(f"/admin/sessions/{s1.id}/generate", data={"strategy": "compact"}).status_code == 403
    assert client.post("/admin/data/students/1/toggle").status_code == 403


def test_cross_role_portal_isolation(client):
    login(client, "1EC25CS001", "Student@123")
    assert client.get("/faculty/").status_code == 403
    login(client, "CSF01", "Faculty@123")
    assert client.get("/student/").status_code == 403


def test_student_sees_only_own_published_data(client, generated, admin):
    from app.models import SeatAllocation, Student
    from app.services import workflow_service
    login(client, "1EC25CS001", "Student@123")
    assert b"has not been published" in client.get("/student/timetable").data  # validated but unpublished
    workflow_service.approve(generated, admin)
    workflow_service.publish(generated, admin)
    me = Student.query.filter_by(usn="1EC25CS001").one()
    page = client.get("/student/timetable").data.decode()
    other = Student.query.filter(Student.usn != me.usn, Student.semester_id != me.semester_id).first()
    assert me.usn in page and other.usn not in page
    mine = SeatAllocation.query.filter_by(version_id=generated.id, student_id=me.id).count()
    assert page.count("badge-status badge-primary mono") == mine


def test_csrf_protection_enabled():
    class CsrfConfig(TestConfig):
        WTF_CSRF_ENABLED = True
    app = create_app(CsrfConfig)
    with app.app_context():
        db.create_all()
        from app.seed import create_admin
        create_admin()
        db.session.commit()
        c = app.test_client()
        r = c.post("/login", data={"username": "admin", "password": "Admin@123"})
        assert r.status_code == 400  # missing CSRF token
        db.drop_all()


def test_security_headers_and_cookie_flags(client, app):
    r = client.get("/login")
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "Content-Security-Policy" in r.headers
    assert app.config["SESSION_COOKIE_HTTPONLY"] and app.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_xss_is_escaped(client, app):
    from app.models import Department
    login(client, "admin", "Admin@123")
    client.post("/admin/data/departments/new", data={"code": "XSS", "name": "<script>alert(1)</script>", "is_active": "on"})
    assert Department.query.filter_by(code="XSS").first() is not None
    page = client.get("/admin/data/departments").data
    assert b"<script>alert(1)</script>" not in page and b"&lt;script&gt;" in page


def test_sql_injection_in_search_is_harmless(client):
    login(client, "admin", "Admin@123")
    r = client.get("/admin/data/students?q=%27%20OR%201%3D1%20--")
    assert r.status_code == 200 and b"No students match" in r.data


def test_open_redirect_blocked(client):
    r = client.post("/login?next=https://evil.example/", data={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 302 and "evil.example" not in r.headers["Location"]


def test_deactivated_user_cannot_login(client, app):
    from app.models import User
    u = User.query.filter_by(username="CSF02").one()
    u.active = False
    db.session.commit()
    assert login(client, "CSF02", "Faculty@123").status_code == 403


def test_demo_credentials_hidden_without_demo_data(client, app):
    from app.models import User
    assert b"Demonstration accounts" in client.get("/login").data  # demo dataset loaded
    User.query.filter_by(username="CSF01").one().active = False
    db.session.delete(User.query.filter_by(username="CSF01").one())
    db.session.commit()
    page = client.get("/login").data
    assert b"Demonstration accounts" not in page and b"Admin@123" not in page
