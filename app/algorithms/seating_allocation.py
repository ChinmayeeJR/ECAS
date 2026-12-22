"""Student-level seating allocation.

Seat pattern
------------
A room is a rows x cols grid. With a same-subject gap g, a row only uses every (g+1)-th
column, so two students of the same subject always have at least g empty seats between
them. With ``stagger_rows`` the pattern is shifted on alternate rows so nobody sits
directly in front of or behind another student (with g = 1 this is a checkerboard).
Usable seats = min(physical capacity, seats in the pattern). Because ECAS never places
two examinations in one room in the same slot, every student in a room writes the same
subject, so the pattern itself guarantees the separation. Separation is never claimed
when the pattern was relaxed: the relaxation is reported explicitly.

Student placement
-----------------
1. Students of an exam are grouped by (department, section).
2. distribute_branches: groups are interleaved round-robin before being dealt to rooms, so
   every room receives a proportional mix of branches.
3. separate_branch: inside a room, each seat gets the student from the largest remaining
   group that differs from the occupied neighbours to the left and in front, a
   "reorganise string" greedy with a max-heap behaviour, deterministic by group key.
"""
from collections import defaultdict, deque


def seat_label(row, col, rows):
    """Row letter + column number (A01, B05 …); numeric fallback for very deep rooms."""
    if rows <= 26:
        return f"{chr(65 + row)}{col + 1:02d}"
    return f"R{row + 1}C{col + 1}"


def seat_pattern(rows, cols, capacity, gap=0, stagger=False):
    """Ordered list of (row, col) usable seats (0-based) under the separation policy."""
    step = gap + 1
    positions = []
    for r in range(rows):
        offset = ((r % 2) * ((step + 1) // 2)) % step if (stagger and step > 1) else 0
        for c in range(offset, cols, step):
            positions.append((r, c))
    return positions[:capacity]


def usable_seats(room, policy):
    gap = int(policy.get("same_subject_gap", 0) or 0)
    return len(seat_pattern(room.rows, room.cols, room.capacity, gap, bool(policy.get("stagger_rows"))))


def interleave_groups(students):
    """Round-robin across (dept, section) groups, largest group first, USN order inside groups."""
    groups = defaultdict(list)
    for s in students:
        groups[s.group].append(s)
    queues = [deque(sorted(v, key=lambda s: s.usn)) for _, v in
              sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    out = []
    while queues:
        nxt = []
        for q in queues:
            out.append(q.popleft())
            if q:
                nxt.append(q)
        queues = nxt
    return out


def _order_in_room(students, positions, separate_branch):
    """Assign students to positions; returns list of (student, (row, col))."""
    if not separate_branch:
        return list(zip(sorted(students, key=lambda s: s.usn), positions))
    remaining = defaultdict(deque)
    for s in sorted(students, key=lambda s: s.usn):
        remaining[s.group].append(s)
    placed = {}
    result = []
    for pos in positions[:len(students)]:
        r, c = pos
        left = next((placed[(r, cc)] for cc in range(c - 1, -1, -1) if (r, cc) in placed), None)
        front = next((placed[(rr, c)] for rr in range(r - 1, -1, -1) if (rr, c) in placed), None)
        avoid_both = {g for g in (left, front) if g is not None}
        live = [g for g in remaining if remaining[g]]
        live.sort(key=lambda g: (-len(remaining[g]), g))
        choice = (next((g for g in live if g not in avoid_both), None)
                  or next((g for g in live if g != left), None)
                  or live[0])
        student = remaining[choice].popleft()
        placed[pos] = choice
        result.append((student, pos))
    return result


def allocate_exam_seating(students, room_allocs, policy):
    """
    students:    list[StudentSpec] registered for the exam
    room_allocs: list of dicts {key, room: RoomSpec, count, relaxed}
    policy:      seating policy dict
    Returns (seats, report). seats = list of dicts {key, student_id, row, col, seat_no, label}
    rows/cols are 1-based in the output.
    """
    total = sum(a["count"] for a in room_allocs)
    if total != len(students):
        raise ValueError(f"room allocation seats {total} != registered students {len(students)}")

    ordered = (interleave_groups(students) if policy.get("distribute_branches")
               else sorted(students, key=lambda s: s.usn))
    gap = int(policy.get("same_subject_gap", 0) or 0)
    stagger = bool(policy.get("stagger_rows"))
    seats, report = [], {"rooms": []}
    idx = 0
    for alloc in room_allocs:
        room = alloc["room"]
        chunk = ordered[idx: idx + alloc["count"]]
        idx += alloc["count"]
        eff_gap, eff_stagger = (0, False) if alloc.get("relaxed") else (gap, stagger)
        positions = seat_pattern(room.rows, room.cols, room.capacity, eff_gap, eff_stagger)
        if len(positions) < len(chunk):
            raise ValueError(f"room {room.number}: {len(chunk)} students but only {len(positions)} usable seats")
        placed = _order_in_room(chunk, positions, policy.get("separate_branch"))
        for student, (r, c) in placed:
            seats.append({"key": alloc["key"], "student_id": student.id, "row": r + 1, "col": c + 1,
                          "seat_no": r * room.cols + c + 1, "label": seat_label(r, c, room.rows)})
        report["rooms"].append({
            "room": room.number, "students": len(chunk), "usable": len(positions),
            "relaxed": bool(alloc.get("relaxed")),
            "same_branch_adjacent": same_branch_adjacency(
                [(r, c, s.group) for s, (r, c) in placed], eff_gap),
        })
    return seats, report


def same_branch_adjacency(occupied, gap):
    """Count neighbouring pairs (same row within gap+1 columns, or directly front/back) sharing a group."""
    pos = {(r, c): g for r, c, g in occupied}
    count = 0
    for (r, c), g in pos.items():
        for dc in range(1, gap + 2):
            if pos.get((r, c + dc)) == g:
                count += 1
                break
            if (r, c + dc) in pos:
                break
        if pos.get((r + 1, c)) == g:
            count += 1
    return count


def separation_violations(occupied, gap, stagger):
    """Pairs of same-subject students closer than the policy allows. occupied: [(row, col)]."""
    pos = set(occupied)
    bad = []
    for (r, c) in sorted(pos):
        for dc in range(1, gap + 1):
            if (r, c + dc) in pos:
                bad.append(((r, c), (r, c + dc)))
        if stagger and gap >= 1 and (r + 1, c) in pos:
            bad.append(((r, c), (r + 1, c)))
    return bad
