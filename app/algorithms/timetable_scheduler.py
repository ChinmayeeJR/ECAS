"""Slot-aware timetable scheduler (DSATUR over real exam slots).

Colours are actual exam slots in chronological order. DSATUR picks the most constrained
examination next, and a slot is *feasible* for it only if:

  * no conflicting (adjacent) examination already occupies that slot      [hard]
  * the examination's duration fits inside the slot                       [hard]
  * no student would exceed the configured exams-per-day limit             [hard]
  * the rooms still free in that slot can seat every registered student   [hard]
    (Greedy Best-Fit over the free rooms using policy-aware usable seats)

Among feasible slots:
  * COMPACT chooses the earliest slot.
  * SPREAD chooses the slot that maximises the smallest day-gap to the slots of already
    scheduled conflicting exams (then the weighted sum of gaps, then the least-loaded
    slot, then the earliest), which spreads each student's exams apart.

If SPREAD cannot place every exam, the scheduler automatically retries with COMPACT and
reports the fallback. Locked examinations are pre-coloured, validated, and never moved.
When no valid timetable exists the result lists every unplaceable exam with the exact
reason each slot was rejected. An invalid timetable is never returned as a success.
"""
from collections import defaultdict

from .conflict_graph import ConflictGraph
from .room_allocation import allocate_slot, best_fit_rooms
from .timetable_coloring import dsatur

INF = float("inf")


class _State:
    def __init__(self, exams, slots, rooms, max_per_day):
        self.exams = exams
        self.slots = slots
        self.rooms = rooms               # {room_id: (usable, physical, sort_key)}
        self.max_per_day = max_per_day
        self.slot_of = {}
        self.slot_exams = defaultdict(list)
        self.free_rooms = {s: set(rooms) for s in slots}
        self.room_plan = {}             # exam_id -> [(room_id, count)]
        self.relaxed = {}               # exam_id -> bool (seating gap relaxed)
        self.day_count = defaultdict(int)  # (student, day) -> exams that day

    def place(self, exam_id, slot_id, alloc, relaxed):
        ex, sl = self.exams[exam_id], self.slots[slot_id]
        self.slot_of[exam_id] = slot_id
        self.slot_exams[slot_id].append(exam_id)
        self.room_plan[exam_id] = alloc
        self.relaxed[exam_id] = relaxed
        for room_id, _ in alloc:
            self.free_rooms[slot_id].discard(room_id)
        for s in ex.students:
            self.day_count[(s, sl.day)] += 1


def _room_fit(state, exam, slot_id, allow_relax):
    """Return (allocation, relaxed) or None."""
    need = len(exam.students)
    free = [(r, state.rooms[r][0], state.rooms[r][2]) for r in state.free_rooms[slot_id]]
    alloc = best_fit_rooms(need, free)
    if alloc is not None:
        return alloc, False
    if allow_relax:
        free_phys = [(r, state.rooms[r][1], state.rooms[r][2]) for r in state.free_rooms[slot_id]]
        alloc = best_fit_rooms(need, free_phys)
        if alloc is not None:
            return alloc, True
    return None


def _check_slot(state, graph, exam, slot_id, allow_relax, explain=False):
    """Feasibility of placing exam in slot. Returns (ok, fit, reasons)."""
    slot = state.slots[slot_id]
    reasons = []
    clashing = [(state.exams[n].code, w) for n, w in graph.neighbors(exam.id).items()
                if state.slot_of.get(n) == slot_id]
    if clashing:
        if not explain:
            return False, None, None
        reasons.append("student clash with " + ", ".join(f"{c} ({w} shared)" for c, w in sorted(clashing)))
    if exam.duration > slot.length:
        if not explain:
            return False, None, None
        reasons.append(f"duration {exam.duration} min exceeds slot length {slot.length} min")
    if state.max_per_day:
        over = sum(1 for s in exam.students if state.day_count[(s, slot.day)] >= state.max_per_day)
        if over:
            if not explain:
                return False, None, None
            reasons.append(f"{over} student(s) already have {state.max_per_day} exam(s) that day")
    fit = _room_fit(state, exam, slot_id, allow_relax)
    if fit is None:
        if not explain:
            return False, None, None
        free = state.free_rooms[slot_id]
        usable = sum(state.rooms[r][0] for r in free)
        reasons.append(f"rooms insufficient: needs {len(exam.students)} seats, only {usable} usable seats "
                       f"free in {len(free)} room(s)")
    return (not reasons), fit, reasons


def _run(exams, slots, rooms, max_per_day, strategy, allow_relax):
    graph = ConflictGraph({e.id: e.students for e in exams.values()}, {e.id: e.code for e in exams.values()})
    state = _State(exams, slots, rooms, max_per_day)
    slot_ids = sorted(slots, key=lambda s: slots[s].order)
    failures = []

    # ---- 1. Locked examinations are fixed first and never moved -------------------------
    precolored = {}
    for exam in sorted((e for e in exams.values() if e.locked_slot is not None), key=lambda e: e.code):
        if exam.locked_slot not in slots:
            failures.append({"exam": exam.code, "type": "locked",
                             "reasons": ["locked slot does not belong to this session"]})
            continue
        ok, fit, reasons = _check_slot(state, graph, exam, exam.locked_slot, allow_relax, explain=True)
        if not ok:
            failures.append({"exam": exam.code, "type": "locked",
                             "slot": exam.locked_slot,
                             "reasons": ["locked slot is infeasible: " + "; ".join(reasons)]})
            continue
        state.place(exam.id, exam.locked_slot, *fit)
        precolored[exam.id] = exam.locked_slot
    if failures:
        return state, graph, failures

    # ---- 2. DSATUR over the remaining examinations -------------------------------------
    def choose(v, forbidden, _coloring):
        exam = exams[v]
        candidates = []
        for sid in slot_ids:
            if sid in forbidden:
                continue
            ok, fit, _ = _check_slot(state, graph, exam, sid, allow_relax)
            if ok:
                candidates.append((sid, fit))
        if not candidates:
            return None
        if strategy == "compact":
            sid, fit = candidates[0]
        else:
            def spread_key(item):
                sid = item[0]
                day = slots[sid].day
                gaps = [(abs(day - slots[state.slot_of[n]].day), w)
                        for n, w in graph.neighbors(v).items() if n in state.slot_of]
                min_gap = min((g for g, _ in gaps), default=INF)
                weighted = sum(min(g, 7) * w for g, w in gaps)
                return (-min_gap, -weighted, len(state.slot_exams[sid]), slots[sid].order)
            sid, fit = min(candidates, key=spread_key)
        state.place(v, sid, *fit)
        return sid

    def on_fail(v):
        exam = exams[v]
        per_slot = []
        for sid in slot_ids:
            _, _, reasons = _check_slot(state, graph, exam, sid, allow_relax, explain=True)
            per_slot.append({"slot": sid, "reasons": reasons})
        failures.append({"exam": exam.code, "type": "unplaceable", "students": len(exam.students),
                         "slots": per_slot})

    dsatur(graph, choose, precolored=precolored, on_fail=on_fail)
    return state, graph, failures


def _repack(state):
    """Best-Fit-Decreasing re-pack of each slot; adopted only if it is no worse."""
    for sid, exam_ids in state.slot_exams.items():
        if any(state.relaxed.get(e) for e in exam_ids):
            continue  # keep the explicitly relaxed allocation untouched
        demands = [(e, len(state.exams[e].students), state.exams[e].code) for e in exam_ids]
        rooms = [(r, state.rooms[r][0], state.rooms[r][2]) for r in state.rooms]
        plan, failed = allocate_slot(demands, rooms)
        if failed is not None:
            continue
        def cost(p):
            used = [r for e in exam_ids for r, _ in p.get(e, [])]
            return (len(used), sum(state.rooms[r][0] for r in used))
        current = {e: state.room_plan[e] for e in exam_ids}
        if cost(plan) <= cost(current):
            for e in exam_ids:
                state.room_plan[e] = plan.get(e, [])


def schedule(exams, slots, rooms, strategy="spread", max_per_day=0, allow_relax=False):
    """
    exams:  list[ExamSpec]       slots: list[SlotSpec]
    rooms:  list[(RoomSpec, usable_seats)]  – usable seats already reflect the seating policy
    Returns a dict with success flag, assignment, room plan, diagnostics and fallback info.
    """
    exam_map = {e.id: e for e in exams}
    slot_map = {s.id: s for s in slots}
    room_map = {r.id: (usable, r.capacity, r.number) for r, usable in rooms}

    attempts = [strategy] if strategy == "compact" else ["spread", "compact"]
    result = None
    for attempt in attempts:
        state, graph, failures = _run(exam_map, slot_map, room_map, max_per_day, attempt, allow_relax)
        result = {
            "success": not failures,
            "strategy_requested": strategy,
            "strategy_used": attempt,
            "fallback": attempt != strategy,
            "assignment": dict(state.slot_of),
            "room_plan": state.room_plan,
            "relaxed": {e: r for e, r in state.relaxed.items() if r},
            "failures": failures,
            "graph_stats": {"exams": len(graph.vertices), "edges": graph.num_edges,
                            "students": graph.total_students,
                            "slots_used": len(set(state.slot_of.values()))},
        }
        if not failures:
            _repack(state)
            result["room_plan"] = state.room_plan
            break
        if any(f["type"] == "locked" for f in failures):
            break  # locked conflicts are independent of strategy
    if result["fallback"] and result["success"]:
        result["message"] = ("SPREAD strategy could not place every examination; "
                             "fell back to COMPACT scheduling, which succeeded.")
    elif result["success"]:
        result["message"] = f"{result['strategy_used'].upper()} strategy scheduled all examinations."
    else:
        result["message"] = "No valid timetable exists under the current constraints."
    return result


def slot_gaps(assignment, slots, exams):
    """Per-student minimum day gap between consecutive exams (quality metric)."""
    slot_map = {s.id: s for s in slots}
    per_student = defaultdict(list)
    for e in exams:
        if e.id in assignment:
            for s in e.students:
                per_student[s].append(slot_map[assignment[e.id]].day)
    gaps = []
    for days in per_student.values():
        days.sort()
        if len(days) > 1:
            gaps.append(min(b - a for a, b in zip(days, days[1:])))
    if not gaps:
        return {"avg_min_gap_days": None, "students_back_to_back": 0}
    return {"avg_min_gap_days": round(sum(gaps) / len(gaps), 2),
            "students_back_to_back": sum(1 for g in gaps if g == 0)}
