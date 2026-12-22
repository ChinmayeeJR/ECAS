"""ECAS – Exam Cell Automation Suite.

Layering:  routes (presentation)  ->  services (application, DB <-> plain data)
           ->  algorithms (pure Python scheduling engine, no Flask / DB imports)  ->  models (database)
"""
import os
from datetime import datetime

from flask import Flask, render_template, request
from flask_login import current_user

from config import Config
from .extensions import csrf, db, login_manager
from .utils.clock import utcnow


def create_app(config_class=Config):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_class)
    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "warning"
    login_manager.session_protection = "strong"

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    from .routes.admin import bp as admin_bp
    from .routes.auth import bp as auth_bp
    from .routes.common import bp as common_bp
    from .routes.faculty import bp as faculty_bp
    from .routes.student import bp as student_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(common_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(faculty_bp, url_prefix="/faculty")
    app.register_blueprint(student_bp, url_prefix="/student")

    from .utils import template_filters
    template_filters.register(app)

    from .cli import register_cli
    register_cli(app)

    @app.context_processor
    def inject_globals():
        unread = 0
        if current_user.is_authenticated:
            from .models import Notification
            unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
        return {
            "institution_name": app.config["INSTITUTION_NAME"],
            "institution_short": app.config["INSTITUTION_SHORT"],
            "unread_notifications": unread,
            "now": datetime.now(),
            "utcnow": utcnow,
        }

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; font-src 'self' data:; frame-ancestors 'self'",
        )
        return resp

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("errors/error.html", code=403, title="Access denied",
                               message="You do not have permission to access this page."), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("errors/error.html", code=404, title="Page not found",
                               message="The page you requested does not exist."), 404

    @app.errorhandler(413)
    def too_large(e):
        return render_template("errors/error.html", code=413, title="File too large",
                               message="Uploads are limited to 8 MB."), 413

    @app.errorhandler(500)
    def server_error(e):
        db.session.rollback()
        return render_template("errors/error.html", code=500, title="Something went wrong",
                               message="An unexpected error occurred. The operation was rolled back."), 500

    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        return render_template("errors/error.html", code=400, title="Security check failed",
                               message="Your form expired or the CSRF token was missing. Please retry."), 400

    with app.app_context():
        if app.config.get("AUTO_CREATE_DB", True) and not app.testing:
            db.create_all()

    return app
