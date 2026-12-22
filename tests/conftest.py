import pytest

from app import create_app
from app.extensions import db
from config import TestConfig


@pytest.fixture()
def app():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        from app.seed import seed_demo
        seed_demo(with_schedule=False, verbose=lambda *a: None)
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def admin(app):
    from app.models import User
    return User.query.filter_by(username="admin").one()


@pytest.fixture()
def s1(app):
    from app.models import ExamSession
    return ExamSession.query.filter(ExamSession.name.like("Semester End%")).one()


@pytest.fixture()
def generated(app, s1, admin):
    from app.services import timetable_service
    out = timetable_service.generate(s1, user=admin)
    assert out.success, out.message
    return out.version


def login(client, username, password):
    client.post("/logout")
    return client.post("/login", data={"username": username, "password": password})
