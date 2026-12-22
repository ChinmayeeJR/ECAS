"""Shared helpers for generation services: run logging, failure handling, version helpers."""
import json
import time
from dataclasses import dataclass, field

from ..extensions import db
from ..models import GenerationRun, ScheduleVersion
from ..utils.audit import log_action
from ..utils.notify import notify_role


@dataclass
class Outcome:
    success: bool
    message: str
    report: dict = field(default_factory=dict)
    version: object = None
    run: object = None


class Timer:
    def __init__(self):
        self.t0 = time.perf_counter()

    @property
    def ms(self):
        return int((time.perf_counter() - self.t0) * 1000)


def next_version_no(session_id):
    current = db.session.query(db.func.max(ScheduleVersion.version_no)).filter_by(session_id=session_id).scalar()
    return (current or 0) + 1


def record_run(session, run_type, success, message, report, user=None, version=None, timer=None,
               strategy_requested=None, strategy_used=None):
    run = GenerationRun(session_id=session.id, run_type=run_type, success=success, message=message[:500],
                        report_json=json.dumps(report, default=str), version_id=version.id if version else None,
                        duration_ms=timer.ms if timer else None, created_by_id=user.id if user else None,
                        strategy_requested=strategy_requested, strategy_used=strategy_used)
    db.session.add(run)
    return run


def fail(session, run_type, message, report, user=None, timer=None, notify=True, **kw):
    """Roll back everything pending, then durably record the failed attempt and alert admins."""
    db.session.rollback()
    report = dict(report or {})
    report.setdefault("message", message)
    run = record_run(session, run_type, False, message, report, user=user, timer=timer, **kw)
    log_action(f"{run_type}.failed", "ExamSession", session.id, {"message": message})
    if notify:
        notify_role("admin", f"{run_type.replace('_', ' ').title()} failed – {session.name}", message, "danger",
                    link=f"/admin/sessions/{session.id}/runs")
    db.session.commit()
    return Outcome(False, message, report, None, run)


def supersede_older(session_id, keep_version_id):
    """Older, never-published working versions are superseded by a newer one (history is kept)."""
    for v in ScheduleVersion.query.filter(ScheduleVersion.session_id == session_id,
                                          ScheduleVersion.id != keep_version_id,
                                          ScheduleVersion.status.in_(("GENERATED", "VALIDATED", "APPROVED"))):
        v.status = "SUPERSEDED"
