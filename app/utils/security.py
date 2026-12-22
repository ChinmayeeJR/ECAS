from functools import wraps
from urllib.parse import urljoin, urlparse

from flask import abort, request
from flask_login import current_user


def role_required(*roles):
    """Server-side role gate. Unauthenticated -> login redirect handled by Flask-Login; wrong role -> 403."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                from flask import current_app
                return current_app.login_manager.unauthorized()
            if not current_user.has_role(*roles):
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def is_safe_redirect(target):
    if not target:
        return False
    host = urlparse(request.host_url)
    dest = urlparse(urljoin(request.host_url, target))
    return dest.scheme in ("http", "https") and host.netloc == dest.netloc


def back_or(default, candidate=None):
    """Redirect target: a same-origin candidate (form 'back' field or Referer) or the default."""
    target = candidate or request.referrer
    return target if is_safe_redirect(target) else default
