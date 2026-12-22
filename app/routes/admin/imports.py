from flask import abort, flash, make_response, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from ...services import import_service
from ...utils.audit import log_action
from . import bp


@bp.route("/import")
def import_center():
    return render_template("admin/import.html", entities=import_service.ENTITIES)


@bp.route("/import/template/<entity>.<fmt>")
def import_template(entity, fmt):
    if entity not in import_service.ENTITIES or fmt not in ("csv", "xlsx"):
        abort(404)
    data, mime = import_service.template_bytes(entity, fmt)
    resp = make_response(data)
    resp.headers["Content-Type"] = mime
    resp.headers["Content-Disposition"] = f'attachment; filename="ecas_{entity}_template.{fmt}"'
    return resp


@bp.route("/import/upload", methods=["POST"])
def import_upload():
    entity = request.form.get("entity")
    file = request.files.get("file")
    if entity not in import_service.ENTITIES:
        flash("Choose what to import.", "danger")
        return redirect(url_for("admin.import_center"))
    if not file or not file.filename:
        flash("Choose a CSV or Excel file.", "danger")
        return redirect(url_for("admin.import_center"))
    filename = secure_filename(file.filename)
    try:
        header, records = import_service.parse_upload(filename, file.read())
    except import_service.ImportErrorBadFile as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.import_center"))
    if len(records) > 20000:
        flash("At most 20,000 rows per import.", "danger")
        return redirect(url_for("admin.import_center"))
    token = import_service.stage(entity, filename, header, records)
    log_action("import.upload", entity, None, {"file": filename, "rows": len(records)}, commit=True)
    return redirect(url_for("admin.import_preview", token=token))


@bp.route("/import/preview/<token>")
def import_preview(token):
    staged = import_service.load_stage(token)
    if not staged:
        flash("This import preview has expired. Upload the file again.", "warning")
        return redirect(url_for("admin.import_center"))
    result = import_service.validate_rows(staged["entity"], staged["header"], staged["records"])
    rows = result["rows"]
    return render_template("admin/import_preview.html", token=token, staged=staged, result=result,
                           spec=import_service.ENTITIES[staged["entity"]],
                           valid=sum(1 for r in rows if not r["errors"]), invalid=sum(1 for r in rows if r["errors"]))


@bp.route("/import/commit/<token>", methods=["POST"])
def import_commit(token):
    staged = import_service.load_stage(token)
    if not staged:
        flash("This import preview has expired. Upload the file again.", "warning")
        return redirect(url_for("admin.import_center"))
    mode = request.form.get("mode", "all_or_nothing")
    if mode not in ("all_or_nothing", "skip_invalid"):
        abort(400)
    result = import_service.commit_import(staged["entity"], staged["header"], staged["records"], mode)
    log_action("import.commit", staged["entity"], None,
               {"file": staged["filename"], "mode": mode, "inserted": result["inserted"], "ok": result["ok"]},
               commit=True)
    if result["ok"]:
        import_service.drop_stage(token)
    flash(result["message"], "success" if result["ok"] else "danger")
    return render_template("admin/import_result.html", result=result, staged=staged,
                           spec=import_service.ENTITIES[staged["entity"]], token=token)
