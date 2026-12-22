"""Seating service: generate seat rows for allocations and build visual room plans."""
from collections import defaultdict

from ..algorithms.seating_allocation import allocate_exam_seating, seat_label
from ..extensions import db
from ..models import Department, Examination, ExamSlot, Room, RoomAllocation, SeatAllocation, Student, Subject


def seat_exam(exam, students, allocs_with_ids, rooms_by_id, policy):
    """
    allocs_with_ids: list of dicts with 'id' (RoomAllocation id), room_id, count, relaxed
    Returns (seat row dicts ready for bulk insert, report)
    """
    room_allocs = [{"key": a["id"], "room": rooms_by_id[a["room_id"]], "count": a["count"],
                    "relaxed": a["relaxed"]} for a in allocs_with_ids]
    seats, report = allocate_exam_seating(students, room_allocs, policy)
    by_key = {a["id"]: a for a in allocs_with_ids}
    rows = []
    for s in seats:
        a = by_key[s["key"]]
        rows.append({"version_id": a["version_id"], "room_allocation_id": a["id"], "exam_id": exam.id,
                     "subject_id": exam.subject_id, "slot_id": a["slot_id"], "room_id": a["room_id"],
                     "student_id": s["student_id"], "row_no": s["row"], "col_no": s["col"],
                     "seat_no": s["seat_no"], "seat_label": s["label"]})
    return rows, report


def room_plan(version_id, allocation_id):
    """Grid model of one room allocation for the visual seating planner."""
    alloc = db.session.get(RoomAllocation, allocation_id)
    if alloc is None or alloc.version_id != version_id:
        return None
    room = alloc.room
    seats = (db.session.query(SeatAllocation, Student.usn, Student.name, Department.code, Student.section)
             .join(Student, Student.id == SeatAllocation.student_id)
             .join(Department, Department.id == Student.department_id)
             .filter(SeatAllocation.room_allocation_id == alloc.id).all())
    grid = [[None] * room.num_cols for _ in range(room.num_rows)]
    for seat, usn, name, dept, section in seats:
        grid[seat.row_no - 1][seat.col_no - 1] = {"usn": usn, "name": name, "dept": dept, "section": section,
                                                  "label": seat.seat_label, "seat_no": seat.seat_no}
    cells = []
    physical_index = 0
    for r in range(room.num_rows):
        row = []
        for c in range(room.num_cols):
            physical_index += 1
            occupant = grid[r][c]
            row.append({"label": seat_label(r, c, room.num_rows), "occupant": occupant,
                        "exists": physical_index <= room.capacity})
        cells.append(row)
    exam = alloc.exam
    return {"alloc": alloc, "room": room, "exam": exam, "subject": exam.subject, "slot": alloc.slot,
            "cells": cells, "occupied": len(seats), "empty": room.capacity - len(seats),
            "depts": sorted({s[3] for s in seats})}


def seat_listing(version_id, order="room", department_id=None, subject_id=None, student_id=None, room_id=None):
    q = (db.session.query(SeatAllocation, Student, Subject, ExamSlot, Room, Department)
         .join(Student, Student.id == SeatAllocation.student_id)
         .join(Examination, Examination.id == SeatAllocation.exam_id)
         .join(Subject, Subject.id == Examination.subject_id)
         .join(ExamSlot, ExamSlot.id == SeatAllocation.slot_id)
         .join(Room, Room.id == SeatAllocation.room_id)
         .join(Department, Department.id == Student.department_id)
         .filter(SeatAllocation.version_id == version_id))
    if department_id:
        q = q.filter(Student.department_id == department_id)
    if subject_id:
        q = q.filter(Subject.id == subject_id)
    if student_id:
        q = q.filter(Student.id == student_id)
    if room_id:
        q = q.filter(Room.id == room_id)
    if order == "subject":
        q = q.order_by(Subject.code, Student.usn)
    elif order == "department":
        q = q.order_by(Department.code, Student.usn, ExamSlot.exam_date, ExamSlot.start_time)
    elif order == "student":
        q = q.order_by(Student.usn, ExamSlot.exam_date, ExamSlot.start_time)
    else:
        q = q.order_by(ExamSlot.exam_date, ExamSlot.start_time, Room.room_number, SeatAllocation.seat_no)
    return q.all()


def allocations_by_slot(version_id):
    rows = (RoomAllocation.query.filter_by(version_id=version_id)
            .join(ExamSlot, ExamSlot.id == RoomAllocation.slot_id)
            .join(Room, Room.id == RoomAllocation.room_id)
            .order_by(ExamSlot.exam_date, ExamSlot.start_time, Room.room_number).all())
    grouped = defaultdict(list)
    for a in rows:
        grouped[a.slot].append(a)
    return grouped
