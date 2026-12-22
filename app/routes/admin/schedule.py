"""Generated schedule versions: timetable, seating, invigilation, validation, workflow."""
from collections import Counter

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from ...extensions import db
from ...models import Department, Examination, ExamSession, InvigilationDuty, ScheduleVersion, Subject
from ...services import (
    data_loader, invigilation_service, room_service, seating_service, timetable_service, workflow_service,
)
from ...services.workflow_service import WorkflowError
from . import bp


def _version(vid):
    return db.session.get(ScheduleVersion, vid) or abort(404)


@bp.route("/sessions/<int:sid>/versions")
def versions(sid):
    s = db.session.get(ExamSession, sid) or abort(404)
    return render_template("admin/versions.html", s=s, items=s.versions)


@bp.route("/versions/<int:vid>")
def version_detail(vid):
    v = _version(vid)
    by_slot, counts, rooms = timetable_service.timetable_grid(v)
    slots = sorted(v.session.slots, key=lambda x: (x.exam_date, x.start_time))
    days = []
    for slot in slots:
        if not days or days[-1][0] != slot.exam_date:
            days.append((slot.exam_date, []))
        days[-1][1].append(slot)
    latest = workflow_service.latest_version(v.session_id)
    return render_template("admin/version_timetable.html", v=v, s=v.session, by_slot=by_slot, counts=counts,
                           rooms=rooms, days=days, slots=slots, latest=latest, stats=v.stats)


@bp.route("/versions/<int:vid>/move", methods=["POST"])
def move_exam(vid):
    v = _version(vid)
    exam_id = request.form.get("exam_id", type=int)
    slot_id = request.form.get("slot_id", type=int)
    try:
        out = timetable_service.move_exam(v, exam_id, slot_id, current_user)
    except WorkflowError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.version_detail", vid=v.id))
    flash(out.message, "success" if out.success else "danger")
    if not out.success and out.run is not None:
        return redirect(url_for("admin.run_detail", rid=out.run.id))
    return redirect(url_for("admin.version_detail", vid=out.version.id if out.success else v.id))


@bp.route("/versions/<int:vid>/move-check")
def move_check(vid):
    """JSON pre-check used by the drag-and-drop timetable: which slots are conflict-free for an exam."""
    v = _version(vid)
    exam_id = request.args.get("exam_id", type=int)
    regs = data_loader.exam_students(v.session_id)
    mine = regs.get(exam_id, set())
    exam = db.session.get(Examination, exam_id) or abort(404)
    by_slot, _, _ = timetable_service.timetable_grid(v)
    result = {}
    for slot in v.session.slots:
        reasons = []
        if exam.duration_min > slot.duration_min:
            reasons.append("too short")
        clash = sum(len(mine & regs.get(e.exam_id, set())) for e in by_slot.get(slot.id, []) if e.exam_id != exam_id)
        if clash:
            reasons.append(f"{clash} student clash(es)")
        result[slot.id] = reasons
    return jsonify(result)


@bp.route("/versions/<int:vid>/graph")
def conflict_graph(vid):
    v = _version(vid)
    r = timetable_service.readiness(v.session)
    by_slot, _, _ = timetable_service.timetable_grid(v)
    slot_index = {s.id: i for i, s in enumerate(sorted(v.session.slots, key=lambda x: (x.exam_date, x.start_time)))}
    assigned = {e.exam_id: slot_index.get(sid) for sid, entries in by_slot.items() for e in entries}
    return render_template("admin/graph.html", v=v, s=v.session, graph=r["graph"], metrics=r["metrics"],
                           assigned=assigned, nslots=len(slot_index))


@bp.route("/versions/<int:vid>/seating")
def seating(vid):
    v = _version(vid)
    grouped = seating_service.allocations_by_slot(v.id)
    alloc_id = request.args.get("alloc", type=int)
    if alloc_id is None and grouped:
        alloc_id = next(iter(grouped.values()))[0].id
    plan = seating_service.room_plan(v.id, alloc_id) if alloc_id else None
    util = room_service.utilization(v.id)
    return render_template("admin/version_seating.html", v=v, s=v.session, grouped=grouped, plan=plan,
                           alloc_id=alloc_id, util=util)


@bp.route("/versions/<int:vid>/seating/list")
def seating_list(vid):
    v = _version(vid)
    order = request.args.get("order", "room")
    if order not in ("room", "subject", "department", "student"):
        order = "room"
    dept = request.args.get("department_id", type=int)
    subj = request.args.get("subject_id", type=int)
    q = (request.args.get("q") or "").strip().upper()
    rows = seating_service.seat_listing(v.id, order, department_id=dept, subject_id=subj)
    if q:
        rows = [r for r in rows if q in r[1].usn or q in r[1].name.upper()]
    return render_template("admin/seating_list.html", v=v, s=v.session, rows=rows[:2000], total=len(rows),
                           order=order, dept=dept, subj=subj, q=q,
                           depts=Department.query.order_by(Department.code).all(),
                           subjects=Subject.query.join(Examination, Examination.subject_id == Subject.id)
                           .filter(Examination.session_id == v.session_id).order_by(Subject.code).all())


@bp.route("/versions/<int:vid>/invigilation")
def invigilation(vid):
    v = _version(vid)
    duties = invigilation_service.duties_for_version(v.id)
    workload = invigilation_service.workload(v.id)
    active = [w for w in workload if w["faculty"].is_active]
    loads = [w["duties"] for w in active]
    fairness = {"min": min(loads, default=0), "max": max(loads, default=0),
                "avg": round(sum(loads) / len(loads), 2) if loads else 0,
                "histogram": sorted(Counter(loads).items())}
    fairness["hist_labels"] = [f"{n} duty" if n == 1 else f"{n} duties" for n, _ in fairness["histogram"]]
    fairness["hist_values"] = [c for _, c in fairness["histogram"]]
    duty_id = request.args.get("duty", type=int)
    candidates = None
    if duty_id:
        duty = db.session.get(InvigilationDuty, duty_id)
        if duty and duty.version_id == v.id:
            candidates = {"duty": duty, "list": invigilation_service.eligible_faculty(duty, v.session, v.id)}
    return render_template("admin/version_invigilation.html", v=v, s=v.session, duties=duties, workload=workload,
                           fairness=fairness, candidates=candidates)


@bp.route("/versions/<int:vid>/invigilation/replace", methods=["POST"])
def duty_replace(vid):
    v = _version(vid)
    try:
        out = invigilation_service.replace_duty(v, request.form.get("duty_id", type=int),
                                                request.form.get("faculty_id", type=int), current_user,
                                                lock=request.form.get("lock") == "on")
    except WorkflowError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.invigilation", vid=v.id))
    flash(out.message, "success" if out.success else "danger")
    return redirect(url_for("admin.invigilation", vid=out.version.id if out.success else v.id))


@bp.route("/versions/<int:vid>/invigilation/<int:did>/lock", methods=["POST"])
def duty_lock(vid, did):
    v = _version(vid)
    duty = db.session.get(InvigilationDuty, did)
    if duty is None or duty.version_id != v.id:
        abort(404)
    out = invigilation_service.toggle_lock(did, current_user)
    flash(out.message, "success")
    return redirect(url_for("admin.invigilation", vid=v.id))


@bp.route("/versions/<int:vid>/invigilation/regenerate", methods=["POST"])
def duty_regenerate(vid):
    v = _version(vid)
    try:
        out = invigilation_service.regenerate(v, current_user)
    except WorkflowError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.invigilation", vid=v.id))
    flash(out.message, "success" if out.success else "danger")
    if not out.success and out.run is not None:
        return redirect(url_for("admin.run_detail", rid=out.run.id))
    return redirect(url_for("admin.invigilation", vid=out.version.id))


@bp.route("/versions/<int:vid>/validation")
def validation(vid):
    v = _version(vid)
    return render_template("admin/version_validation.html", v=v, s=v.session, report=v.validation)


@bp.route("/versions/<int:vid>/validate", methods=["POST"])
def revalidate(vid):
    v = _version(vid)
    report = workflow_service.revalidate(v, current_user)
    flash(f"Validation complete: {report['status']} ({report['total_violations']} violation(s)).",
          "success" if report["valid"] else "danger")
    return redirect(url_for("admin.validation", vid=v.id))


@bp.route("/versions/<int:vid>/approve", methods=["POST"])
def approve(vid):
    v = _version(vid)
    out = workflow_service.approve(v, current_user)
    flash(out.message, "success" if out.success else "danger")
    return redirect(url_for("admin.version_detail", vid=v.id) if out.success else url_for("admin.validation", vid=v.id))


@bp.route("/versions/<int:vid>/publish", methods=["POST"])
def publish(vid):
    v = _version(vid)
    out = workflow_service.publish(v, current_user)
    flash(out.message, "success" if out.success else "danger")
    return redirect(url_for("admin.version_detail", vid=v.id) if out.success else url_for("admin.validation", vid=v.id))


@bp.route("/versions/<int:vid>/revision", methods=["POST"])
def make_revision(vid):
    v = _version(vid)
    try:
        new, cloned = workflow_service.ensure_editable(v, current_user, "Manual revision")
    except WorkflowError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.version_detail", vid=v.id))
    if not cloned:
        flash("This version is already editable.", "info")
        return redirect(url_for("admin.version_detail", vid=v.id))
    out = workflow_service.finalize_modification(new, v.session, current_user, workflow_service.Timer(), "revision",
                                                 f"Revision v{new.version_no} created from v{v.version_no}.")
    flash(out.message, "success" if out.success else "danger")
    return redirect(url_for("admin.version_detail", vid=out.version.id if out.success else v.id))


@bp.route("/api/versions/<int:vid>/stats")
def version_stats(vid):
    v = _version(vid)
    return jsonify({"stats": v.stats, "validation": (v.validation or {}).get("counts"), "status": v.status,
                    "utilization": room_service.utilization(v.id)})

