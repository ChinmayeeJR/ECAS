"""In-app notifications."""
from ..extensions import db
from ..models import Notification, Role, User


def notify_user_ids(user_ids, title, message, category="info", link=None):
    rows = [dict(user_id=uid, title=title, message=message, category=category, link=link, is_read=False)
            for uid in sorted(set(user_ids))]
    if rows:
        db.session.execute(db.insert(Notification), rows)
    return len(rows)


def notify_role(role_name, title, message, category="info", link=None):
    ids = [u.id for u in User.query.join(Role).filter(Role.name == role_name, User.active.is_(True)).all()]
    return notify_user_ids(ids, title, message, category, link)


def notify_students(student_ids, title, message, category="info", link=None):
    if not student_ids:
        return 0
    ids = [uid for (uid,) in db.session.query(User.id).filter(User.student_id.in_(list(student_ids))).all()]
    return notify_user_ids(ids, title, message, category, link)


def notify_faculty(faculty_ids, title, message, category="info", link=None):
    if not faculty_ids:
        return 0
    ids = [uid for (uid,) in db.session.query(User.id).filter(User.faculty_id.in_(list(faculty_ids))).all()]
    return notify_user_ids(ids, title, message, category, link)
