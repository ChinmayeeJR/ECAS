import json

from flask import has_request_context, request
from flask_login import current_user

from ..extensions import db
from ..models import AuditLog


def log_action(action, entity=None, entity_id=None, details=None, commit=False):
    """Append an audit record to the current transaction (committed with it)."""
    user_id = username = None
    ip = None
    if has_request_context():
        ip = request.headers.get("X-Forwarded-For", request.remote_addr)
        if current_user and current_user.is_authenticated:
            user_id, username = current_user.id, current_user.username
    if details is not None and not isinstance(details, str):
        details = json.dumps(details, default=str)
    db.session.add(AuditLog(user_id=user_id, username=username, action=action, entity=entity,
                            entity_id=str(entity_id) if entity_id is not None else None,
                            details=details, ip_address=ip))
    if commit:
        db.session.commit()
