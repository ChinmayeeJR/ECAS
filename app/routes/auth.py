from datetime import timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db
from ..models import User
from ..utils.audit import log_action
from ..utils.security import is_safe_redirect
from ..utils.clock import utcnow

bp = Blueprint("auth", __name__)


DEMO_USERNAMES = ("CSF01", "1EC25CS001")


@bp.app_context_processor
def _login_page_context():
    """Show the demonstration-accounts box only while the demo dataset is loaded."""
    if request.endpoint != "auth.login":
        return {}
    return {"demo_mode": User.query.filter(User.username.in_(DEMO_USERNAMES)).count() == len(DEMO_USERNAMES)}

HOME = {"admin": "admin.dashboard", "faculty": "faculty.dashboard", "student": "student.dashboard"}


def home_for(user):
    return url_for(HOME.get(user.role_name, "auth.login"))


@bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    return redirect(url_for("auth.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first() if username else None
        generic = "Invalid username or password."
        if user and user.locked_until and user.locked_until > utcnow():
            mins = int((user.locked_until - utcnow()).total_seconds() // 60) + 1
            flash(f"Account temporarily locked after repeated failed attempts. Try again in {mins} minute(s).", "danger")
            log_action("auth.locked", "User", user.id, commit=True)
            return render_template("auth/login.html", username=username), 429
        if user is None or not user.check_password(password):
            if user:
                user.failed_logins += 1
                if user.failed_logins >= current_app.config["MAX_FAILED_LOGINS"]:
                    user.locked_until = utcnow() + timedelta(minutes=current_app.config["LOCKOUT_MINUTES"])
                    user.failed_logins = 0
            log_action("auth.failed", "User", user.id if user else None, {"username": username[:40]})
            db.session.commit()
            flash(generic, "danger")
            return render_template("auth/login.html", username=username), 401
        if not user.is_active:
            flash("This account has been deactivated. Contact the examination cell.", "danger")
            return render_template("auth/login.html", username=username), 403
        user.failed_logins = 0
        user.locked_until = None
        user.last_login_at = utcnow()
        session.clear()  # prevent session fixation
        login_user(user, remember=False)
        session.permanent = True
        log_action("auth.login", "User", user.id)
        db.session.commit()
        nxt = request.args.get("next")
        return redirect(nxt if is_safe_redirect(nxt) else home_for(user))
    return render_template("auth/login.html", username="")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_action("auth.logout", "User", current_user.id, commit=True)
    logout_user()
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))
