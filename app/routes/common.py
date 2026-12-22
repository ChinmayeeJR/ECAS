"""Routes shared by all roles: profile, password change, notifications."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import Notification
from ..utils.audit import log_action
from ..utils.security import is_safe_redirect

bp = Blueprint("common", __name__)


def password_problems(pw):
    problems = []
    if len(pw) < 8:
        problems.append("at least 8 characters")
    if not any(c.isdigit() for c in pw):
        problems.append("a digit")
    if not any(c.isalpha() for c in pw):
        problems.append("a letter")
    return problems


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not current_user.check_password(current):
            flash("Current password is incorrect.", "danger")
        elif new != confirm:
            flash("New passwords do not match.", "danger")
        elif password_problems(new):
            flash("Password must contain " + ", ".join(password_problems(new)) + ".", "danger")
        else:
            current_user.set_password(new)
            log_action("auth.password_change", "User", current_user.id)
            db.session.commit()
            flash("Password updated.", "success")
        return redirect(url_for("common.profile"))
    return render_template("common/profile.html")


@bp.route("/notifications")
@login_required
def notifications():
    items = (Notification.query.filter_by(user_id=current_user.id)
             .order_by(Notification.created_at.desc()).limit(200).all())
    return render_template("common/notifications.html", items=items)


@bp.route("/notifications/<int:nid>/open", methods=["POST"])
@login_required
def open_notification(nid):
    n = db.session.get(Notification, nid)
    if n is None or n.user_id != current_user.id:
        abort(404)
    n.is_read = True
    db.session.commit()
    return redirect(n.link if n.link and is_safe_redirect(n.link) else url_for("common.notifications"))


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    flash("All notifications marked as read.", "success")
    return redirect(url_for("common.notifications"))
