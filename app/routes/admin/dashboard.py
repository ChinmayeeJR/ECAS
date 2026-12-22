from flask import render_template
from flask_login import current_user

from ...services import dashboard_service
from . import bp


@bp.route("/")
def dashboard():
    return render_template("admin/dashboard.html", d=dashboard_service.admin_dashboard(current_user))
