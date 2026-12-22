"""Administrator / exam-cell blueprint. Every route is guarded server-side by role."""
from flask import Blueprint

from ...utils.security import role_required

bp = Blueprint("admin", __name__)


@bp.before_request
@role_required("admin")
def _require_admin():
    return None


from . import dashboard, masterdata, imports, sessions, schedule, reports, users  # noqa: E402,F401
