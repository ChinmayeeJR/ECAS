"""Independent clash detection engine.

This module deliberately shares NO code with the generators. It re-derives every rule from a
raw snapshot of what is stored in the database (built by validation_service with its own
queries) and reports each violation with the affected entities, the reason and a suggested
correction. Hard violations block approval and publication.

Buckets (as shown on the validation report):
    timetable  – student clashes, missing exams, duration, locked exams, invalid slots, daily limit
    room       – a room double-booked within a slot, duplicate allocations
    seating    – seat double-booking, duplicate/invalid seat records, separation rules
    faculty    – faculty double booking, unavailability, duty limits, subject policy, duplicates
    capacity   – room capacity / usable seat overflow
    missing_students     – registered students without a seat
    missing_invigilators – rooms without their required invigilators
    system     – session consistency and silently ignored registrations
"""
from collections import Counter, defaultdict

BUCKETS = ["timetable", "room", "seating", "faculty", "capacity", "missing_students", "missing_invigilators",
           "system"]
BUCKET_LABELS = {
    "timetable": "Timetable Conflicts", "room": "Room Conflicts", "seating": "Seating Conflicts",
    "faculty": "Faculty Conflicts", "capacity": "Capacity Violations",
    "missing_students": "Missing Student Allocations", "missing_invigilators": "Missing Invigilators",
    "system": "System Integrity",
}

CHECKS = [
    (1, "timetable", "No student has two examinations in the same slot"),
    (2, "timetable", "No examination is missing from the timetable"),
    (3, "timetable", "Examination duration fits the allocated slot"),
    (4, "timetable", "Locked examinations remain unchanged"),
    (5, "timetable", "No invalid slot assignments exist"),
    (6, "room", "No room is allocated to multiple examinations in the same slot"),
    (7, "capacity", "Room capacity is never exceeded"),
    (8, "missing_students", "Every registered student is assigned a room"),
    (9, "room", "No duplicate room allocations exist"),
    (10, "missing_students", "Every eligible student has exactly one seat per examination"),
    (11, "seating", "No two students occupy the same seat"),
    (12, "capacity", "No seat lies outside the room / exceeds capacity"),
    (13, "seating", "Seating assignments match room allocations"),
    (14, "seating", "No invalid or duplicate student seating records exist"),
    (15, "seating", "Seating separation rules satisfied or explicitly reported infeasible"),
    (16, "faculty", "No faculty member is assigned to two rooms in the same slot"),
    (17, "faculty", "No unavailable faculty member receives a duty"),
    (18, "faculty", "No faculty member exceeds the maximum duty limit"),
    (19, "faculty", "Subject restriction policies are respected"),
    (20, "missing_invigilators", "Every room has its required invigilators"),
    (21, "faculty", "No duplicate duty allocations exist"),
    (22, "system", "No unscheduled examination exists"),
    (23, "system", "No missing student registration is silently ignored"),
    (24, "system", "All assignments belong to the correct examination session"),
    (25, "timetable", "Students do not exceed the daily examination limit"),
]


def required_invigilators(students, rules):
    # Independent re-implementation (intentionally not imported from the allocator).
    if students <= 0:
        return 0
    rules = sorted(rules, key=lambda r: r[0])
    for limit, count in rules:
        if students <= limit:
            return count
    last_limit, last_count = rules[-1]
    band = max(1, last_limit - (rules[-2][0] if len(rules) > 1 else 0))
    return last_count + -(-(students - last_limit) // band)


class Report:
    def __init__(self):
        self.violations = []
        self.warnings = []
        self.check_counts = Counter()

    def add(self, check, message, suggestion, **entities):
        bucket = next(b for n, b, _ in CHECKS if n == check)
        self.violations.append({"check": check, "bucket": bucket, "message": message,
                                "suggestion": suggestion, "entities": entities})
        self.check_counts[check] += 1

    def warn(self, check, message, **entities):
        self.warnings.append({"check": check, "message": message, "entities": entities})

    def to_dict(self, stats=None):
        counts = {b: 0 for b in BUCKETS}
        for v in self.violations:
            counts[v["bucket"]] += 1
        return {
            "valid": not self.violations,
            "status": "VALIDATED SUCCESSFULLY" if not self.violations else "VALIDATION FAILED",
            "counts": counts,
            "labels": BUCKET_LABELS,
            "total_violations": len(self.violations),
            "checks": [{"no": n, "bucket": b, "title": t, "violations": self.check_counts.get(n, 0)}
                       for n, b, t in CHECKS],
            "violations": self.violations[:500],
            "truncated": max(0, len(self.violations) - 500),
            "warnings": self.warnings[:200],
            "stats": stats or {},
        }


def validate(snap):
    """
    snap: dict produced by validation_service.build_snapshot (plain Python data only).
    Returns the report dict.
    """
    rep = Report()
    session_id = snap["session_id"]
    exams = snap["exams"]                      # id -> {code, duration, locked_slot, session_id, subject_id}
    slots = snap["slots"]                      # id -> {session_id, day, length, label}
    regs = snap["registrations"]               # exam_id -> set(student_id)  (active students)
    entries = snap["entries"]                  # list {id, exam_id, slot_id, session_id, version_session_id}
    rooms = snap["rooms"]                      # id -> {number, capacity, rows, cols, active}
    allocs = snap["room_allocations"]          # list {id, exam_id, slot_id, room_id, count, seat_capacity, relaxed, entry_id}
    seats = snap["seats"]                      # list {id, alloc_id, exam_id, slot_id, room_id, student_id, row, col}
    duties = snap["duties"]                    # list {id, alloc_id, slot_id, faculty_id, position}
    faculty = snap["faculty"]                  # id -> {code, active, max_duties, subject_ids}
    unavailable = snap["unavailable"]          # set (faculty_id, slot_id)
    policy = snap["seating_policy"]
    rules = snap["invigilator_rules"]
    names = snap.get("student_names", {})

    def sname(sid):
        return names.get(sid, f"student#{sid}")

    def ecode(eid):
        return exams[eid]["code"] if eid in exams else f"exam#{eid}"

    def slabel(sid):
        return slots[sid]["label"] if sid in slots else f"slot#{sid}"

    # ---------------- TIMETABLE ---------------------------------------------------------
    slot_of = {}
    entry_count = Counter(e["exam_id"] for e in entries)
    for e in entries:
        if entry_count[e["exam_id"]] > 1 and e["exam_id"] in slot_of:
            rep.add(5, f"Exam {ecode(e['exam_id'])} appears {entry_count[e['exam_id']]} times in the timetable.",
                    "Remove duplicate timetable entries and regenerate.", exam=ecode(e["exam_id"]))
            continue
        if e["slot_id"] not in slots:
            rep.add(5, f"Exam {ecode(e['exam_id'])} is assigned to slot #{e['slot_id']} which does not exist "
                       "in this session.", "Move the exam to a valid slot.", exam=ecode(e["exam_id"]))
            continue
        if e["exam_id"] not in exams:
            rep.add(24, f"Timetable entry #{e['id']} references exam #{e['exam_id']} outside this session.",
                    "Delete the stray entry and regenerate.")
            continue
        slot_of[e["exam_id"]] = e["slot_id"]

    for eid, ex in sorted(exams.items(), key=lambda kv: kv[1]["code"]):
        if eid not in slot_of:
            rep.add(2, f"Exam {ex['code']} is not in the timetable.",
                    "Regenerate the timetable or add more slots.", exam=ex["code"])
            rep.add(22, f"Exam {ex['code']} is unscheduled.", "Schedule the exam before approval.", exam=ex["code"])
            continue
        sid = slot_of[eid]
        if ex["duration"] > slots[sid]["length"]:
            rep.add(3, f"Exam {ex['code']} lasts {ex['duration']} min but slot {slabel(sid)} is only "
                       f"{slots[sid]['length']} min.", "Move the exam to a longer slot or shorten its duration.",
                    exam=ex["code"], slot=slabel(sid))
        if ex.get("locked_slot") is not None and ex["locked_slot"] != sid:
            rep.add(4, f"Locked exam {ex['code']} was moved from {slabel(ex['locked_slot'])} to {slabel(sid)}.",
                    "Restore the locked slot or unlock the exam explicitly.", exam=ex["code"])

    # student clashes: student -> slot -> exams
    student_slot = defaultdict(lambda: defaultdict(list))
    for eid, studs in regs.items():
        if eid in slot_of:
            for s in studs:
                student_slot[s][slot_of[eid]].append(eid)
    clash_pairs = 0
    for s, by_slot in student_slot.items():
        for sid, eids in by_slot.items():
            if len(eids) > 1:
                clash_pairs += 1
                rep.add(1, f"{sname(s)} has {len(eids)} exams ({', '.join(sorted(ecode(e) for e in eids))}) "
                           f"in slot {slabel(sid)}.",
                        "Move one of the exams to a slot where these students are free.",
                        student=sname(s), slot=slabel(sid), exams=sorted(ecode(e) for e in eids))
    limit = snap.get("max_exams_per_day") or 0
    if limit:
        for s, by_slot in student_slot.items():
            per_day = Counter()
            for sid, eids in by_slot.items():
                per_day[slots[sid]["day"]] += len(eids)
            for day, n in per_day.items():
                if n > limit:
                    rep.add(25, f"{sname(s)} has {n} exams on the same day (limit {limit}).",
                            "Spread the exams across more days.", student=sname(s))

    # ---------------- ROOMS -------------------------------------------------------------
    alloc_by_id = {}
    room_slot = defaultdict(list)
    exam_room_pairs = Counter()
    for a in allocs:
        alloc_by_id[a["id"]] = a
        room_slot[(a["slot_id"], a["room_id"])].append(a)
        exam_room_pairs[(a["exam_id"], a["room_id"])] += 1
        if a["exam_id"] not in slot_of or slot_of[a["exam_id"]] != a["slot_id"]:
            rep.add(24, f"Room {rooms.get(a['room_id'], {}).get('number', a['room_id'])} is booked for exam "
                        f"{ecode(a['exam_id'])} in {slabel(a['slot_id'])}, which is not that exam's timetable slot.",
                    "Regenerate room allocation for this exam.", exam=ecode(a["exam_id"]))
        room = rooms.get(a["room_id"])
        if room is None or not room["active"]:
            rep.add(24, f"Allocation #{a['id']} uses an inactive or unknown room.", "Reallocate the exam.",
                    exam=ecode(a["exam_id"]))
            continue
        if a["count"] > room["capacity"] or a["count"] > a["seat_capacity"]:
            rep.add(7, f"Room {room['number']} holds {a['count']} students for {ecode(a['exam_id'])} but its "
                       f"capacity is {room['capacity']} (usable {a['seat_capacity']}).",
                    "Allocate an additional room.", room=room["number"], exam=ecode(a["exam_id"]))
    for (sid, rid), lst in room_slot.items():
        if len(lst) > 1:
            rep.add(6, f"Room {rooms.get(rid, {}).get('number', rid)} is allocated to "
                       f"{len(lst)} exams ({', '.join(sorted(ecode(a['exam_id']) for a in lst))}) in {slabel(sid)}.",
                    "Move one exam to another room.", room=rooms.get(rid, {}).get("number"), slot=slabel(sid))
    for (eid, rid), n in exam_room_pairs.items():
        if n > 1:
            rep.add(9, f"Exam {ecode(eid)} has {n} duplicate allocations of room "
                       f"{rooms.get(rid, {}).get('number', rid)}.", "Merge duplicate room allocations.")

    # ---------------- SEATING -----------------------------------------------------------
    seat_count_by_alloc = Counter()
    seats_by_exam_student = Counter()
    seat_positions = defaultdict(list)
    student_slot_seats = Counter()
    occupied_by_alloc = defaultdict(list)
    for st in seats:
        a = alloc_by_id.get(st["alloc_id"])
        if a is None:
            rep.add(13, f"Seat {st['id']} of {sname(st['student_id'])} references a missing room allocation.",
                    "Regenerate seating.", student=sname(st["student_id"]))
            continue
        if (a["exam_id"], a["slot_id"], a["room_id"]) != (st["exam_id"], st["slot_id"], st["room_id"]):
            rep.add(13, f"Seat of {sname(st['student_id'])} does not match its room allocation.",
                    "Regenerate seating.", student=sname(st["student_id"]))
        if st["student_id"] not in regs.get(st["exam_id"], set()):
            rep.add(14, f"{sname(st['student_id'])} is seated for {ecode(st['exam_id'])} without an active "
                        "registration.", "Remove the seat or register the student.",
                    student=sname(st["student_id"]), exam=ecode(st["exam_id"]))
        room = rooms.get(st["room_id"], {})
        if not (1 <= st["row"] <= room.get("rows", 0) and 1 <= st["col"] <= room.get("cols", 0)):
            rep.add(12, f"Seat R{st['row']}C{st['col']} of {sname(st['student_id'])} lies outside room "
                        f"{room.get('number')}.", "Regenerate seating for this room.")
        seat_count_by_alloc[a["id"]] += 1
        seats_by_exam_student[(st["exam_id"], st["student_id"])] += 1
        seat_positions[(st["slot_id"], st["room_id"], st["row"], st["col"])].append(st)
        student_slot_seats[(st["slot_id"], st["student_id"])] += 1
        occupied_by_alloc[a["id"]].append((st["row"] - 1, st["col"] - 1))

    for key, lst in seat_positions.items():
        if len(lst) > 1:
            rep.add(11, f"Seat R{key[2]}C{key[3]} in room {rooms.get(key[1], {}).get('number')} is shared by "
                        f"{', '.join(sname(s['student_id']) for s in lst)}.", "Reassign one student.")
    for (eid, s), n in seats_by_exam_student.items():
        if n > 1:
            rep.add(14, f"{sname(s)} has {n} seats for exam {ecode(eid)}.", "Delete duplicate seat records.",
                    student=sname(s))
    for (sid, s), n in student_slot_seats.items():
        if n > 1:
            rep.add(11, f"{sname(s)} is seated in {n} places during {slabel(sid)}.", "Resolve the timetable clash.",
                    student=sname(s))
    for a in allocs:
        n = seat_count_by_alloc.get(a["id"], 0)
        room = rooms.get(a["room_id"], {})
        if n != a["count"]:
            rep.add(13, f"Room {room.get('number')} for {ecode(a['exam_id'])} expects {a['count']} students but "
                        f"{n} seats are recorded.", "Regenerate seating for this exam.")
        if n > room.get("capacity", 0):
            rep.add(12, f"Room {room.get('number')} has {n} seated students, capacity {room.get('capacity')}.",
                    "Move students to another room.")

    # every registered student seated exactly once per scheduled exam
    for eid, studs in regs.items():
        if eid not in slot_of:
            continue
        missing = [s for s in studs if seats_by_exam_student.get((eid, s), 0) == 0]
        allocated = sum(a["count"] for a in allocs if a["exam_id"] == eid)
        if allocated < len(studs):
            rep.add(8, f"Exam {ecode(eid)} has {len(studs)} registered students but rooms for only {allocated}.",
                    "Allocate more rooms for this exam.", exam=ecode(eid))
        for s in sorted(missing)[:50]:
            rep.add(10, f"{sname(s)} has no seat for {ecode(eid)}.", "Regenerate seating for this exam.",
                    student=sname(s), exam=ecode(eid))

    # separation rules (one exam per room per slot => everyone in a room shares the subject)
    gap = int(policy.get("same_subject_gap", 0) or 0)
    stagger = bool(policy.get("stagger_rows"))
    for a in allocs:
        occ = set(occupied_by_alloc.get(a["id"], []))
        if a["relaxed"]:
            rep.warn(15, f"Seating gap relaxed in room {rooms.get(a['room_id'], {}).get('number')} for "
                         f"{ecode(a['exam_id'])}: the required gap of {gap} was infeasible with available rooms "
                         "(best-effort policy). Students of this subject may sit adjacently.",
                     exam=ecode(a["exam_id"]))
            continue
        bad = 0
        for (r, c) in occ:
            if any((r, c + d) in occ for d in range(1, gap + 1)) or (stagger and gap >= 1 and (r + 1, c) in occ):
                bad += 1
        if bad:
            rep.add(15, f"{bad} same-subject seat pair(s) in room {rooms.get(a['room_id'], {}).get('number')} "
                        f"for {ecode(a['exam_id'])} violate the required gap of {gap}.",
                    "Regenerate seating or relax the seating policy.", exam=ecode(a["exam_id"]))

    # ---------------- INVIGILATION ------------------------------------------------------
    fac_slot = defaultdict(list)
    load = Counter()
    pos_count = Counter()
    duty_by_alloc = Counter()
    for d in duties:
        a = alloc_by_id.get(d["alloc_id"])
        fname = faculty.get(d["faculty_id"], {}).get("code", d["faculty_id"])
        if a is None or a["slot_id"] != d["slot_id"]:
            rep.add(24, f"Duty #{d['id']} for {fname} references a missing or mismatched room allocation.",
                    "Regenerate invigilation.", faculty=fname)
            continue
        fac_slot[(d["faculty_id"], d["slot_id"])].append(d)
        load[d["faculty_id"]] += 1
        pos_count[(d["alloc_id"], d["position"])] += 1
        duty_by_alloc[d["alloc_id"]] += 1
        f = faculty.get(d["faculty_id"])
        if f is None or not f["active"]:
            rep.add(17, f"Inactive faculty {fname} holds a duty in {slabel(d['slot_id'])}.",
                    "Replace with an active faculty member.", faculty=fname)
            continue
        if (d["faculty_id"], d["slot_id"]) in unavailable:
            rep.add(17, f"{fname} is marked unavailable in {slabel(d['slot_id'])} but has a duty.",
                    "Replace the invigilator for this duty.", faculty=fname, slot=slabel(d["slot_id"]))
        if snap.get("own_subject_policy") == "disallow" and exams.get(a["exam_id"], {}).get("subject_id") in f["subject_ids"]:
            rep.add(19, f"{fname} invigilates own subject {ecode(a['exam_id'])} (policy disallows).",
                    "Assign a faculty member who does not teach this subject.", faculty=fname)
    for (fid, sid), lst in fac_slot.items():
        if len(lst) > 1:
            fname = faculty.get(fid, {}).get("code", fid)
            rep.add(16, f"{fname} is assigned to {len(lst)} rooms in {slabel(sid)}.",
                    "Replace the faculty member in one of the rooms.", faculty=fname, slot=slabel(sid))
    for fid, n in load.items():
        mx = faculty.get(fid, {}).get("max_duties", 0)
        if n > mx:
            rep.add(18, f"{faculty.get(fid, {}).get('code', fid)} has {n} duties (limit {mx}).",
                    "Move duties to less loaded faculty.")
    for key, n in pos_count.items():
        if n > 1:
            rep.add(21, f"Duty position {key[1]} of allocation #{key[0]} is assigned {n} times.",
                    "Remove the duplicate duty.")
    for a in allocs:
        need = required_invigilators(a["count"], rules)
        have = duty_by_alloc.get(a["id"], 0)
        if have < need:
            rep.add(20, f"Room {rooms.get(a['room_id'], {}).get('number')} ({ecode(a['exam_id'])}, "
                        f"{slabel(a['slot_id'])}) has {have} of {need} required invigilators.",
                    "Add faculty availability or raise duty limits, then regenerate invigilation.",
                    room=rooms.get(a["room_id"], {}).get("number"), exam=ecode(a["exam_id"]))

    # ---------------- SYSTEM ------------------------------------------------------------
    for e in entries:
        if e["session_id"] != session_id or e.get("version_session_id", session_id) != session_id:
            rep.add(24, f"Timetable entry #{e['id']} belongs to session {e['session_id']}, not {session_id}.",
                    "Remove the foreign entry.")
    for sid, s in slots.items():
        if s["session_id"] != session_id:
            rep.add(24, f"Slot {slabel(sid)} belongs to another session.", "Remove the foreign slot.")
    for item in snap.get("orphan_registrations", []):
        rep.add(23, f"Subject {item['code']} has {item['count']} registration(s) in this session's scope but no "
                    "examination record.", "Sync examinations for the session or remove the registrations.",
                subject=item["code"])
    if snap.get("inactive_registrations"):
        rep.warn(23, f"{snap['inactive_registrations']} registration(s) belong to inactive students and were "
                     "excluded from seating.")
    for eid, studs in regs.items():
        if not studs and eid in exams:
            rep.warn(23, f"Exam {ecode(eid)} has no registered students; no room or invigilator is required.")

    stats = {
        "exams": len(exams), "scheduled": len(slot_of), "room_allocations": len(allocs),
        "seats": len(seats), "duties": len(duties), "students": len({s for v in regs.values() for s in v}),
    }
    return rep.to_dict(stats)
