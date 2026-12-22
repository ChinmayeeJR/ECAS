"""Room allocation service: turns the scheduler's room plan into allocation records and
supports single-exam re-allocation (used by manual timetable moves)."""
from collections import defaultdict

from ..algorithms.room_allocation import best_fit_rooms
from ..extensions import db
from ..models import Room, RoomAllocation


def plan_allocations(room_plan, relaxed, rooms_by_id, usable, assignment):
    """Flatten {exam_id: [(room_id, count)]} into deterministic allocation dicts."""
    out = []
    for exam_id, alloc in room_plan.items():
        if exam_id not in assignment:
            continue
        for room_id, count in alloc:
            room = rooms_by_id[room_id]
            is_relaxed = bool(relaxed.get(exam_id))
            out.append({"exam_id": exam_id, "slot_id": assignment[exam_id], "room_id": room_id, "count": count,
                        "seat_capacity": room.capacity if is_relaxed else usable[room_id],
                        "room_capacity": room.capacity, "relaxed": is_relaxed})
    out.sort(key=lambda a: (a["slot_id"], a["exam_id"], rooms_by_id[a["room_id"]].number))
    return out


def allocate_single_exam(required, free_rooms, usable, allow_relax):
    """free_rooms: list[RoomSpec]. Returns (alloc, relaxed) or (None, False)."""
    alloc = best_fit_rooms(required, [(r.id, usable[r.id], r.number) for r in free_rooms])
    if alloc is not None:
        return alloc, False
    if allow_relax:
        alloc = best_fit_rooms(required, [(r.id, r.capacity, r.number) for r in free_rooms])
        if alloc is not None:
            return alloc, True
    return None, False


def utilization(version_id):
    """Per-room utilisation for a version."""
    rows = (db.session.query(Room.room_number, Room.capacity, RoomAllocation.allocated_count,
                             RoomAllocation.seat_capacity)
            .join(Room, Room.id == RoomAllocation.room_id).filter(RoomAllocation.version_id == version_id).all())
    agg = defaultdict(lambda: {"sessions": 0, "seated": 0, "capacity": 0, "usable": 0})
    for number, cap, count, usable in rows:
        a = agg[number]
        a["sessions"] += 1
        a["seated"] += count
        a["capacity"] += cap
        a["usable"] += usable
    out = []
    for number in sorted(agg):
        a = agg[number]
        out.append({"room": number, **a,
                    "utilization": round(100 * a["seated"] / a["capacity"], 1) if a["capacity"] else 0,
                    "usable_utilization": round(100 * a["seated"] / a["usable"], 1) if a["usable"] else 0})
    return out
