STATUS_STYLES = {
    "DRAFT": ("secondary", "bi-pencil"),
    "GENERATED": ("info", "bi-cpu"),
    "VALIDATED": ("teal", "bi-shield-check"),
    "APPROVED": ("primary", "bi-patch-check"),
    "PUBLISHED": ("success", "bi-broadcast"),
    "SUPERSEDED": ("light", "bi-archive"),
    "ACTIVE": ("success", "bi-check-circle"),
    "INACTIVE": ("secondary", "bi-pause-circle"),
    "GRADUATED": ("info", "bi-mortarboard"),
    "SUSPENDED": ("danger", "bi-x-octagon"),
}


def register(app):
    @app.template_filter("status_badge")
    def status_badge(status):
        from markupsafe import Markup, escape
        color, icon = STATUS_STYLES.get(status, ("secondary", "bi-circle"))
        return Markup(f'<span class="badge-status badge-{color}"><i class="bi {icon}"></i>{escape(status)}</span>')

    @app.template_filter("dt")
    def fmt_dt(value, fmt="%d %b %Y, %H:%M"):
        return value.strftime(fmt) if value else "—"

    @app.template_filter("d")
    def fmt_d(value, fmt="%d %b %Y"):
        return value.strftime(fmt) if value else "—"

    @app.template_filter("t")
    def fmt_t(value):
        return value.strftime("%H:%M") if value else "—"

    @app.template_filter("pct")
    def pct(value, total):
        return round(100.0 * value / total, 1) if total else 0.0
