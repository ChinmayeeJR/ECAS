"""User accounts, audit log and announcements."""
import secrets

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ...extensions import db
from ...models import Announcement, AuditLog, ExamSession, Role, User
from ...utils.audit import log_action
from ...utils.security import back_or
from ...utils.notify import notify_role
from ..common import password_problems
from . import bp


@bp.route("/users")
def users():
    q = User.query.join(Role)
    role = request.args.get("role")
    if role in ("admin", "faculty", "student"):
        q = q.filter(Role.name == role)
    term = (request.args.get("q") or "").strip()
    if term:
        q = q.filter(db.or_(User.username.ilike(f"%{term}%"), User.full_name.ilike(f"%{term}%")))
    page = q.order_by(Role.name, User.username).paginate(page=request.args.get("page", 1, type=int),
                                                         per_page=current_app.config["ITEMS_PER_PAGE"],
                                                         error_out=False)
    return render_template("admin/users.html", page=page, role=role, term=term)


@bp.route("/users/new", methods=["POST"])
def user_create():
    username = (request.form.get("username") or "").strip()
    name = (request.form.get("full_name") or "").strip()
    pw = request.form.get("password") or ""
    if not username or not name or len(username) > 40:
        flash("Username and name are required.", "danger")
    elif User.query.filter(db.func.lower(User.username) == username.lower()).first():
        flash("Username already exists.", "danger")
    elif password_problems(pw):
        flash("Password must contain " + ", ".join(password_problems(pw)) + ".", "danger")
    else:
        u = User(username=username, full_name=name, email=(request.form.get("email") or None),
                 role_id=Role.query.filter_by(name="admin").one().id)
        u.set_password(pw)
        db.session.add(u)
        log_action("user.create", "User", username)
        db.session.commit()
        flash(f"Administrator {username} created.", "success")
    return redirect(url_for("admin.users", role="admin"))


@bp.route("/users/<int:uid>/action", methods=["POST"])
def user_action(uid):
    u = db.session.get(User, uid) or abort(404)
    action = request.form.get("action")
    if action == "toggle":
        if u.id == current_user.id:
            flash("You cannot deactivate your own account.", "danger")
        else:
            u.active = not u.active
            log_action("user.activate" if u.active else "user.deactivate", "User", u.id)
            flash(f"{u.username} {'activated' if u.active else 'deactivated'}.", "success")
    elif action == "reset":
        temp = "Ecas@" + secrets.token_hex(3)
        u.set_password(temp)
        u.failed_logins, u.locked_until = 0, None
        log_action("user.reset_password", "User", u.id)
        flash(f"Temporary password for {u.username}: {temp}", "warning")
    elif action == "unlock":
        u.failed_logins, u.locked_until = 0, None
        log_action("user.unlock", "User", u.id)
        flash(f"{u.username} unlocked.", "success")
    else:
        abort(400)
    db.session.commit()
    return redirect(back_or(url_for("admin.users")))


@bp.route("/audit")
def audit():
    q = AuditLog.query
    action = (request.args.get("action") or "").strip()
    if action:
        q = q.filter(AuditLog.action.ilike(f"%{action}%"))
    user = (request.args.get("user") or "").strip()
    if user:
        q = q.filter(AuditLog.username.ilike(f"%{user}%"))
    page = q.order_by(AuditLog.created_at.desc()).paginate(page=request.args.get("page", 1, type=int), per_page=50,
                                                            error_out=False)
    return render_template("admin/audit.html", page=page, action=action, user=user)


@bp.route("/announcements", methods=["GET", "POST"])
def announcements():
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        body = (request.form.get("body") or "").strip()
        audience = request.form.get("audience")
        sid = request.form.get("session_id", type=int)
        if not title or not body or audience not in ("all", "student", "faculty") or len(title) > 150:
            flash("Title, message and audience are required.", "danger")
        else:
            a = Announcement(title=title, body=body[:5000], audience=audience, created_by_id=current_user.id,
                             session_id=sid if sid and db.session.get(ExamSession, sid) else None)
            db.session.add(a)
            roles = ["student", "faculty"] if audience == "all" else [audience]
            for r in roles:
                notify_role(r, f"Announcement: {title}", body[:300], "info",
                            link="/student/" if r == "student" else "/faculty/")
            log_action("announcement.create", "Announcement", title)
            db.session.commit()
            flash("Announcement published and notifications sent.", "success")
        return redirect(url_for("admin.announcements"))
    items = Announcement.query.order_by(Announcement.created_at.desc()).all()
    return render_template("admin/announcements.html", items=items,
                           sessions=ExamSession.query.order_by(ExamSession.start_date.desc()).all())


@bp.route("/announcements/<int:aid>/toggle", methods=["POST"])
def announcement_toggle(aid):
    a = db.session.get(Announcement, aid) or abort(404)
    a.is_active = not a.is_active
    log_action("announcement.toggle", "Announcement", a.id)
    db.session.commit()
    flash("Announcement updated.", "success")
    return redirect(url_for("admin.announcements"))
