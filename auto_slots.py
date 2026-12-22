"""Create exam slots automatically for one session.

Usage (from the project root):
    python auto_slots.py "Session name" --dry-run
    python auto_slots.py "Session name" [--per-day 1] [--spare 1]
"""
import argparse
import sys

from run import app
from app.extensions import db
from app.models import ExamSession
from app.services.slot_planner import create_slots, plan_slots


def main():
    parser = argparse.ArgumentParser(description="Auto-create exam slots for a session.")
    parser.add_argument("session_name")
    parser.add_argument("--per-day", type=int, default=1, help="slots per day (1 or 2)")
    parser.add_argument("--spare", type=int, default=1, help="spare days on top of the minimum")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without saving")
    args = parser.parse_args()

    with app.app_context():
        session = ExamSession.query.filter_by(name=args.session_name).first()
        if session is None:
            names = [s.name for s in ExamSession.query.order_by(ExamSession.name).all()]
            print(f"No session named {args.session_name!r}. Sessions found: {names or 'none'}")
            sys.exit(1)

        try:
            if args.dry_run:
                plan = plan_slots(session, slots_per_day=args.per_day, spare_days=args.spare)
            else:
                plan = create_slots(session, slots_per_day=args.per_day, spare_days=args.spare)
                db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            print(f"Cannot plan slots: {exc}")
            sys.exit(1)

        print(f"Exams: {plan['exams']}  Students: {plan['students']}  "
              f"Max exams per student: {plan['max_exams_per_student']}")
        print(f"Slots needed (DSATUR): {plan['slots_needed']}  Days needed: {plan['days_needed']}  "
              f"Days used: {plan['days_used']} (spare {plan['spare_days']})")
        for day, label, start, end in plan["slots"]:
            print(f"  {day:%a %d %b %Y}  {label}  {start:%H:%M}-{end:%H:%M}")
        if args.dry_run:
            print("Dry run only: nothing was saved.")
        else:
            print(f"Saved {plan['created']} new slot(s).")


if __name__ == "__main__":
    main()
