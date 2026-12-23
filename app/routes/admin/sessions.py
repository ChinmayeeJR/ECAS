"""Examination sessions: CRUD, slots, examinations, availability, settings, readiness, generation."""
from datetime import datetime

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import (
    OWN_SUBJECT_POLICIES, SESSION_TYPES, STRATEGIES, Department, Examination, ExamSession, ExamSlot, Faculty,
    FacultyAvailability, GenerationRun, Semester, Subject, TimetableEntry,
)
from ...services import slot_planner, timetable_service
from ...utils.audit import log_action
from ...utils.security import back_or
from . import bp


def _session(sid):
    return db.session.get(ExamSession, sid) or abort(404)


def _parse_date(v):
    try:
        return datetime.strptime(v, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _parse_time(v):
    try:
        return datetime.strptime(v, "%H:%M").time()
    except (TypeError, ValueError):
        return None


@bp.route("/sessions")
def sessions():
    items = ExamSession.query.order_by(ExamSession.start_date.desc()).all()
    return render_template("admin/sessions.html", items=items)


@bp.route("/sessions/new", methods=["GET", "POST"])
@bp.route("/sessions/<int:sid>/edit", methods=["GET", "POST"])
def session_form(sid=None):
    s = _session(sid) if sid else None
    errors = {}
    if request.method == "POST":
        f = request.form
        name = (f.get("name") or "").strip()
        start, end = _parse_date(f.get("start_date")), _parse_date(f.get("end_date"))
        dept_ids = [int(x) for x in f.getlist("departments") if x.isdigit()]
        sem_ids = [int(x) for x in f.getlist("semesters") if x.isdigit()]
        if not name or len(name) > 150:
            errors["name"] = "Name is required (max 150 characters)."
        elif ExamSession.query.filter(ExamSession.name == name, ExamSession.id != (s.id if s else 0)).first():
            errors["name"] = "A session with this name already exists."
        if not start or not end:
            errors["dates"] = "Valid start and end dates are required."
        elif end < start:
            errors["dates"] = "End date must be on or after the start date."
        if f.get("session_type") not in SESSION_TYPES:
            errors["session_type"] = "Choose a session type."
        if not dept_ids:
            errors["departments"] = "Select at least one department."
        if not sem_ids:
            errors["semesters"] = "Select at least one semester."
        year = (f.get("academic_year") or "").strip()
        if not year or len(year) > 9:
            errors["academic_year"] = "Academic year is required, e.g. 2026-27."
        if s and s.slots and start and end:
            outside = [x for x in s.slots if not (start <= x.exam_date <= end)]
            if outside:
                errors["dates"] = f"{len(outside)} existing slot(s) fall outside the new date range."
        if not errors:
            is_new = s is None
            s = s or ExamSession(created_by_id=current_user.id)
            s.name, s.session_type, s.academic_year = name, f.get("session_type"), year
            s.start_date, s.end_date = start, end
            s.description = (f.get("description") or "").strip()[:2000]
            s.departments = Department.query.filter(Department.id.in_(dept_ids)).all()
            s.semesters = Semester.query.filter(Semester.id.in_(sem_ids)).all()
            if is_new:
                db.session.add(s)
            db.session.flush()
            added = timetable_service.sync_examinations(s) if is_new else 0
            log_action("session.create" if is_new else "session.update", "ExamSession", s.id, {"name": name})
            db.session.commit()
            flash(f"Session saved." + (f" {added} examination(s) created from subjects in scope." if added else ""),
                  "success")
            return redirect(url_for("admin.session_detail", sid=s.id))
    return render_template("admin/session_form.html", s=s, errors=errors, form=request.form,
                           depts=Department.query.filter_by(is_active=True).order_by(Department.code).all(),
                           sems=Semester.query.order_by(Semester.number).all(), types=SESSION_TYPES)


@bp.route("/sessions/<int:sid>")
def session_detail(sid):
    s = _session(sid)
    tab = request.args.get("tab", "overview")
    counts = {e: len(v) for e, v in timetable_service.data_loader.exam_students(s.id).items()}
    in_scope = (Subject.query.filter(Subject.department_id.in_([d.id for d in s.departments] or [0]),
                                     Subject.is_active.is_(True))
                .filter(~Subject.id.in_([e.subject_id for e in s.examinations] or [0])).order_by(Subject.code).all())
    exams = sorted(s.examinations, key=lambda e: e.subject.code)
    runs = GenerationRun.query.filter_by(session_id=s.id).order_by(GenerationRun.created_at.desc()).limit(5).all()
    return render_template("admin/session_detail.html", s=s, tab=tab, counts=counts, exams=exams, in_scope=in_scope,
                           runs=runs, strategies=STRATEGIES, policies=OWN_SUBJECT_POLICIES)


@bp.route("/sessions/<int:sid>/delete", methods=["POST"])
def session_delete(sid):
    """Delete a session that is not live, together with its slots, exams and generated schedules."""
    s = _session(sid)
    if s.published_version:
        flash("This session has a published schedule that students and faculty can see, so it cannot be deleted.",
              "danger")
        return redirect(url_for("admin.session_detail", sid=s.id))
    name = s.name
    # Remove the generated schedules first so seat rows never outlive the examinations they point at.
    for version in list(s.versions):
        db.session.delete(version)
    db.session.flush()
    db.session.expire(s, ["versions"])
    db.session.delete(s)
    log_action("session.delete", "ExamSession", sid, {"name": name})
    db.session.commit()
    flash(f"Session '{name}' deleted.", "success")
    return redirect(url_for("admin.sessions"))


@bp.route("/sessions/<int:sid>/slots", methods=["POST"])
def slot_add(sid):
    s = _session(sid)
    d = _parse_date(request.form.get("exam_date"))
    st, en = _parse_time(request.form.get("start_time")), _parse_time(request.form.get("end_time"))
    label = (request.form.get("label") or "").strip().upper()[:20] or "FN"
    if not d or not st or not en:
        flash("Date, start time and end time are required.", "danger")
    elif en <= st:
        flash("End time must be after start time.", "danger")
    elif not (s.start_date <= d <= s.end_date):
        flash(f"Slot date must be within the session ({s.start_date:%d %b} – {s.end_date:%d %b %Y}).", "danger")
    else:
        overlap = [x for x in s.slots if x.exam_date == d and st < x.end_time and x.start_time < en]
        if overlap:
            flash(f"Slot overlaps existing slot {overlap[0].display}. Overlapping slots would let one student "
                  "sit two exams at once.", "danger")
        else:
            db.session.add(ExamSlot(session_id=s.id, exam_date=d, start_time=st, end_time=en, label=label))
            log_action("slot.create", "ExamSession", s.id, {"date": str(d), "start": str(st)})
            db.session.commit()
            length = (en.hour * 60 + en.minute) - (st.hour * 60 + st.minute)
            longest = max((e.duration_min for e in s.examinations), default=0)
            msg = f"Slot added ({length} min)."
            if longest > length:
                msg += f" Note: exams longer than {length} min (up to {longest} min) cannot use this slot."
            flash(msg, "success")
    return redirect(url_for("admin.session_detail", sid=s.id, tab="slots"))


@bp.route("/sessions/<int:sid>/slots/<int:slot_id>/delete", methods=["POST"])
def slot_delete(sid, slot_id):
    s = _session(sid)
    slot = db.session.get(ExamSlot, slot_id)
    if slot is None or slot.session_id != s.id:
        abort(404)
    if TimetableEntry.query.filter_by(slot_id=slot.id).first():
        flash("This slot is used by a generated schedule version and cannot be deleted (history is preserved).",
              "danger")
    elif Examination.query.filter_by(locked_slot_id=slot.id).first():
        flash("An examination is locked to this slot. Unlock it first.", "danger")
    else:
        db.session.delete(slot)
        log_action("slot.delete", "ExamSession", s.id, {"slot": slot_id})
        db.session.commit()
        flash("Slot deleted.", "success")
    return redirect(url_for("admin.session_detail", sid=s.id, tab="slots"))


@bp.route("/sessions/<int:sid>/slots/auto", methods=["POST"])
def slots_auto(sid):
    """Create the exam slots automatically: works out the days the registrations need."""
    s = _session(sid)
    back = redirect(url_for("admin.session_detail", sid=s.id, tab="slots"))
    per_day = min(max(request.form.get("per_day", 1, type=int), 1), 2)
    spare = min(max(request.form.get("spare_days", 1, type=int), 0), 5)
    windows = [("FN", _parse_time(request.form.get("fn_start")), _parse_time(request.form.get("fn_end"))),
               ("AN", _parse_time(request.form.get("an_start")), _parse_time(request.form.get("an_end")))][:per_day]
    if any(a is None or b is None or b <= a for _, a, b in windows):
        flash("Enter a valid start and end time for each slot (end after start).", "danger")
        return back
    if per_day == 2 and windows[0][1] < windows[1][2] and windows[1][1] < windows[0][2]:
        flash("The morning and afternoon slots overlap.", "danger")
        return back
    skip = {5} if request.form.get("skip_sat") else set()
    if request.form.get("skip_sun"):
        skip.add(6)
    try:
        plan = slot_planner.create_slots(s, slots_per_day=per_day, windows=windows, skip_weekdays=skip,
                                         spare_days=spare)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return back
    log_action("slots.auto", "ExamSession", s.id, {"created": plan["created"], "days": plan["days_used"]})
    db.session.commit()
    flash(f"{plan['created']} slot(s) created over {plan['days_used']} exam day(s): the exams need at least "
          f"{plan['days_needed']} day(s) ({plan['slots_needed']} slots, up to {plan['max_exams_per_student']} "
          f"exams per student) plus {plan['spare_days']} spare. Run the readiness check next.", "success")
    return back


@bp.route("/sessions/<int:sid>/exams/sync", methods=["POST"])
def exams_sync(sid):
    s = _session(sid)
    added = timetable_service.sync_examinations(s)
    log_action("session.sync_exams", "ExamSession", s.id, {"added": added})
    db.session.commit()
    flash(f"{added} examination(s) added from subjects in scope.", "success")
    return redirect(url_for("admin.session_detail", sid=s.id, tab="exams"))


@bp.route("/sessions/<int:sid>/exams/add", methods=["POST"])
def exam_add(sid):
    s = _session(sid)
    subj = db.session.get(Subject, request.form.get("subject_id", type=int) or 0)
    if subj is None:
        flash("Choose a subject.", "danger")
    elif any(e.subject_id == subj.id for e in s.examinations):
        flash(f"{subj.code} is already in this session.", "warning")
    else:
        db.session.add(Examination(session_id=s.id, subject_id=subj.id, duration_min=subj.exam_duration_min))
        log_action("exam.create", "ExamSession", s.id, {"subject": subj.code})
        db.session.commit()
        flash(f"{subj.code} added.", "success")
    return redirect(url_for("admin.session_detail", sid=s.id, tab="exams"))


def _exam(sid, eid):
    e = db.session.get(Examination, eid)
    if e is None or e.session_id != sid:
        abort(404)
    return e


@bp.route("/sessions/<int:sid>/exams/<int:eid>/update", methods=["POST"])
def exam_update(sid, eid):
    e = _exam(sid, eid)
    action = request.form.get("action")
    if action == "remove":
        if TimetableEntry.query.filter_by(exam_id=e.id).first():
            flash("This exam is part of a generated schedule version and cannot be removed.", "danger")
        else:
            db.session.delete(e)
            log_action("exam.delete", "Examination", eid)
            db.session.commit()
            flash("Examination removed from the session.", "success")
    elif action == "duration":
        d = request.form.get("duration_min", type=int)
        if not d or not (30 <= d <= 360):
            flash("Duration must be between 30 and 360 minutes.", "danger")
        elif e.is_locked and e.locked_slot and d > e.locked_slot.duration_min:
            flash("The new duration does not fit the slot this exam is locked to.", "danger")
        else:
            e.duration_min = d
            log_action("exam.duration", "Examination", e.id, {"duration": d})
            db.session.commit()
            flash(f"{e.subject.code} duration set to {d} min.", "success")
    elif action == "lock":
        out = timetable_service.lock_exam(e, request.form.get("slot_id", type=int))
        flash(out.message, "success" if out.success else "danger")
    elif action == "unlock":
        out = timetable_service.unlock_exam(e)
        flash(out.message, "success")
    return redirect(back_or(url_for("admin.session_detail", sid=sid, tab="exams"), request.form.get("back")))


@bp.route("/sessions/<int:sid>/settings", methods=["POST"])
def session_settings(sid):
    s = _session(sid)
    f = request.form
    errors = []
    strategy = f.get("strategy")
    if strategy not in STRATEGIES:
        errors.append("Invalid strategy.")
    policy = f.get("own_subject_policy")
    if policy not in OWN_SUBJECT_POLICIES:
        errors.append("Invalid own-subject policy.")
    limit = f.get("max_exams_per_day", type=int)
    if limit is None or not (0 <= limit <= 4):
        errors.append("Exams per day must be 0 (no limit) to 4.")
    rules = []
    for i in range(1, 6):
        mx, n = f.get(f"rule_max_{i}", type=int), f.get(f"rule_n_{i}", type=int)
        if mx is None and n is None:
            continue
        if not mx or not n or mx < 1 or n < 1 or n > 20:
            errors.append(f"Invigilator rule {i} needs a positive student limit and 1–20 invigilators.")
        else:
            rules.append([mx, n])
    rules.sort()
    if not rules:
        errors.append("Define at least one invigilator rule.")
    if any(rules[i][0] == rules[i + 1][0] or rules[i][1] > rules[i + 1][1] for i in range(len(rules) - 1)):
        errors.append("Invigilator rules must have increasing student limits and non-decreasing counts.")
    gap = f.get("same_subject_gap", type=int)
    if gap is None or not (0 <= gap <= 3):
        errors.append("Seat gap must be 0–3.")
    enforcement = f.get("enforcement")
    if enforcement not in ("strict", "best_effort"):
        errors.append("Invalid enforcement mode.")
    if errors:
        for e in errors:
            flash(e, "danger")
        return redirect(url_for("admin.session_detail", sid=s.id, tab="settings"))
    s.strategy, s.own_subject_policy, s.max_exams_per_day = strategy, policy, limit
    s.invigilator_rules = rules
    s.seating_policy = {"same_subject_gap": gap, "stagger_rows": f.get("stagger_rows") == "on",
                        "separate_branch": f.get("separate_branch") == "on",
                        "distribute_branches": f.get("distribute_branches") == "on", "enforcement": enforcement}
    log_action("session.settings", "ExamSession", s.id, {"rules": rules, "policy": s.seating_policy})
    db.session.commit()
    flash("Scheduling settings saved. Regenerate to apply them.", "success")
    return redirect(url_for("admin.session_detail", sid=s.id, tab="settings"))


@bp.route("/sessions/<int:sid>/availability", methods=["GET", "POST"])
def availability(sid):
    s = _session(sid)
    faculty = Faculty.query.order_by(Faculty.department_id, Faculty.faculty_code).all()
    slot_ids = [x.id for x in s.slots]
    existing = {(a.faculty_id, a.slot_id): a for a in
                FacultyAvailability.query.filter(FacultyAvailability.slot_id.in_(slot_ids or [0])).all()}
    if request.method == "POST":
        marked = set()
        for key in request.form:
            if key.startswith("u_"):
                try:
                    _, fid, slid = key.split("_")
                    marked.add((int(fid), int(slid)))
                except ValueError:
                    abort(400)
        valid_f = {f.id for f in faculty}
        if any(fid not in valid_f or slid not in slot_ids for fid, slid in marked):
            abort(400)
        reason = (request.form.get("reason") or "").strip()[:150] or None
        changed = 0
        for key, row in existing.items():
            if key not in marked and not row.is_available:
                row.is_available = True
                changed += 1
        for key in marked:
            row = existing.get(key)
            if row is None:
                db.session.add(FacultyAvailability(faculty_id=key[0], slot_id=key[1], is_available=False, reason=reason))
                changed += 1
            elif row.is_available:
                row.is_available, row.reason = False, reason or row.reason
                changed += 1
        log_action("availability.update", "ExamSession", s.id, {"changes": changed, "unavailable": len(marked)})
        db.session.commit()
        flash(f"Availability saved ({changed} change(s)). Re-validate or regenerate affected schedules.", "success")
        return redirect(url_for("admin.availability", sid=s.id))
    unavailable = {k for k, v in existing.items() if not v.is_available}
    return render_template("admin/availability.html", s=s, faculty=faculty, unavailable=unavailable,
                           reasons={k: v.reason for k, v in existing.items()})


@bp.route("/sessions/<int:sid>/readiness")
def readiness(sid):
    s = _session(sid)
    return render_template("admin/readiness.html", s=s, r=timetable_service.readiness(s))


@bp.route("/sessions/<int:sid>/generate", methods=["POST"])
def generate(sid):
    s = _session(sid)
    strategy = request.form.get("strategy") or s.strategy
    if strategy not in STRATEGIES:
        abort(400)
    try:
        out = timetable_service.generate(s, strategy, current_user)
    except IntegrityError:
        db.session.rollback()
        flash("Generation was rolled back by a database constraint.", "danger")
        return redirect(url_for("admin.session_detail", sid=s.id))
    flash(out.message, "success" if out.success else "danger")
    if out.success:
        return redirect(url_for("admin.version_detail", vid=out.version.id))
    return redirect(url_for("admin.run_detail", rid=out.run.id))


@bp.route("/sessions/<int:sid>/runs")
def runs(sid):
    s = _session(sid)
    items = GenerationRun.query.filter_by(session_id=s.id).order_by(GenerationRun.created_at.desc()).all()
    return render_template("admin/runs.html", s=s, items=items)


@bp.route("/runs/<int:rid>")
def run_detail(rid):
    run = db.session.get(GenerationRun, rid) or abort(404)
    return render_template("admin/run_detail.html", run=run, s=db.session.get(ExamSession, run.session_id),
                           report=run.report)
