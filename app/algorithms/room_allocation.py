"""Room allocation: Greedy Best-Fit with bin-packing principles.

For one examination needing N seats we want (1) the fewest rooms and (2) the least waste.

1.  Largest-first until the remainder fits: while no single free room can hold the
    remaining students, take the largest free room. Taking rooms in descending order
    guarantees the minimum room count, because the k largest rooms are the best any
    k-room combination can do.
2.  Best fit for the remainder: once some room can hold what is left, take the
    *smallest* such room.
3.  Waste-reduction pass: try to swap each chosen room for a smaller unused room as long
    as the total still covers N. Repeat until nothing improves.

Example (N = 130, rooms A=100, B=80, C=40): take A (no room fits 130), remainder 30 ->
smallest room holding 30 is C -> A + C = 140 seats, not A + B = 180.

For a whole slot, exams are packed in decreasing size order (Best-Fit Decreasing) so big
examinations get the big halls before smaller ones fragment them.
"""


def best_fit_rooms(required, rooms):
    """
    required: number of students
    rooms:    list of (room_id, usable_seats, sort_key) available for this exam
    Returns list of (room_id, allocated_count) or None if total capacity is insufficient.
    """
    if required <= 0:
        return []
    rooms = [r for r in rooms if r[1] > 0]
    if sum(r[1] for r in rooms) < required:
        return None
    # Deterministic order: capacity, then key.
    free = sorted(rooms, key=lambda r: (r[1], r[2]))
    chosen = []
    remaining = required
    while remaining > 0:
        fits = [r for r in free if r[1] >= remaining]
        pick = fits[0] if fits else free[-1]        # smallest that fits, else the largest
        chosen.append(pick)
        free.remove(pick)
        remaining -= pick[1]

    # Waste-reduction swap pass.
    improved = True
    while improved:
        improved = False
        total = sum(r[1] for r in chosen)
        for i, room in sorted(enumerate(chosen), key=lambda x: (-x[1][1], x[1][2])):
            for cand in free:  # ascending capacity => first valid candidate is the best swap
                if cand[1] < room[1] and total - room[1] + cand[1] >= required:
                    free.remove(cand)
                    free.append(room)
                    free.sort(key=lambda r: (r[1], r[2]))
                    chosen[i] = cand
                    improved = True
                    break
            if improved:
                break

    return distribute(required, chosen)


def distribute(required, chosen):
    """Fill chosen rooms largest-first; the last room takes the remainder."""
    result, remaining = [], required
    for room_id, seats, _key in sorted(chosen, key=lambda r: (-r[1], r[2])):
        take = min(seats, remaining)
        if take > 0:
            result.append((room_id, take))
        remaining -= take
    return result


def allocate_slot(exam_demands, rooms):
    """
    Pack several exams that share a slot into disjoint rooms (Best-Fit Decreasing).

    exam_demands: list of (exam_id, required, sort_key)
    rooms:        list of (room_id, usable_seats, sort_key)
    Returns (plan {exam_id: [(room_id, count)]}, failed_exam_id or None).
    """
    plan = {}
    free = list(rooms)
    for exam_id, required, _ in sorted(exam_demands, key=lambda e: (-e[1], e[2])):
        alloc = best_fit_rooms(required, free)
        if alloc is None:
            return plan, exam_id
        plan[exam_id] = alloc
        used = {r for r, _ in alloc}
        free = [r for r in free if r[0] not in used]
    return plan, None
