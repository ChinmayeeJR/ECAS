"""Faculty invigilation allocation: bipartite matching with min-heap workload balancing.

Model (built per exam slot, processed chronologically):
    left  = invigilation positions in the slot (room allocation x position number)
    right = faculty members
    edge  = faculty f is ELIGIBLE for position p:
              active, available in the slot, below their duty limit, not already locked into
              another room in this slot, and allowed by the own-subject policy.

A matching assigns each faculty member to at most one position, which makes double booking
in a slot impossible by construction. Kuhn's augmenting-path algorithm finds a maximum
matching: when a position's candidates are all taken, it recursively re-routes earlier
positions to alternative faculty instead of failing the way first-come-first-served would.

Fairness (min-heap + load thresholds):
    * Each position's candidate list comes from popping a min-heap keyed on
      (current duties, faculty code), so least-loaded faculty are always tried first.
    * The matching is attempted using only faculty whose load <= L, for increasing L
      (the distinct load levels). The first L that yields a complete matching is used, so the
      heaviest load in each slot is as small as possible (min-max fairness).
    Loads are updated after every slot, so duties spread evenly across the session.
"""
import heapq
from collections import defaultdict


def required_invigilators(students, rules):
    """rules: [[max_students, invigilators], ...] ascending. Beyond the last band, add one
    invigilator per extra block of the last band's size."""
    if students <= 0:
        return 0
    rules = sorted(rules, key=lambda r: r[0])
    for limit, count in rules:
        if students <= limit:
            return count
    last_limit, last_count = rules[-1]
    prev_limit = rules[-2][0] if len(rules) > 1 else 0
    band = max(1, last_limit - prev_limit)
    extra = -(-(students - last_limit) // band)
    return last_count + extra


def kuhn_matching(left, adj):
    """
    Kuhn's algorithm. left: ordered list of left vertices; adj: {u: [v,...]} ordered by preference.
    Returns (match_left {u: v}, augmentations) where augmentations counts re-routed assignments.
    """
    match_right = {}
    stats = {"reroutes": 0}

    def try_assign(u, visited):
        # Pass 1: take the most-preferred *free* candidate directly (no re-routing needed).
        for v in adj.get(u, ()):
            if v not in visited and v not in match_right:
                visited.add(v)
                match_right[v] = u
                return True
        # Pass 2: augmenting path - displace a matched candidate if it can move elsewhere.
        for v in adj.get(u, ()):
            if v in visited:
                continue
            visited.add(v)
            if try_assign(match_right[v], visited):
                stats["reroutes"] += 1
                match_right[v] = u
                return True
        return False

    for u in left:
        try_assign(u, set())
    return {u: v for v, u in match_right.items()}, stats["reroutes"]


def _heap_order(candidates, load, faculty):
    heap = [(load[f], faculty[f].code, f) for f in candidates]
    heapq.heapify(heap)
    return [heapq.heappop(heap)[2] for _ in range(len(heap))]


def allocate_invigilation(positions, faculty, slot_order, unavailable, own_subject_policy="allow",
                          locked=None, initial_load=None):
    """
    positions:   list of dicts {key, slot_id, subject_id, room, label}
    faculty:     list[FacultySpec]
    slot_order:  list of slot ids in chronological order
    unavailable: set of (faculty_id, slot_id)
    locked:      {position_key: faculty_id} pre-assigned (manual locks)
    initial_load:{faculty_id: duties already held}
    Returns dict(assignment {key: faculty_id}, unfilled [diagnostics], loads, stats)
    """
    fac = {f.id: f for f in faculty}
    load = defaultdict(int, initial_load or {})
    locked = dict(locked or {})
    assignment = {}
    unfilled = []
    total_reroutes = 0

    by_slot = defaultdict(list)
    for p in positions:
        by_slot[p["slot_id"]].append(p)

    for slot_id in slot_order:
        slot_positions = sorted(by_slot.get(slot_id, []), key=lambda p: p["key"])
        if not slot_positions:
            continue
        busy = set()
        open_positions = []
        for p in slot_positions:
            if p["key"] in locked:
                f = locked[p["key"]]
                assignment[p["key"]] = f
                busy.add(f)
            else:
                open_positions.append(p)
        # locked duties count towards the load (they are already in initial_load if persisted)

        def eligible(f, p):
            spec = fac[f]
            return (spec.active and (f, slot_id) not in unavailable and f not in busy
                    and load[f] < spec.max_duties
                    and not (own_subject_policy == "disallow" and p["subject_id"] in spec.subject_ids))

        cand = {p["key"]: [f for f in fac if eligible(f, p)] for p in open_positions}
        # Most-constrained positions first (fewest candidates), deterministic by key.
        left = [p["key"] for p in sorted(open_positions, key=lambda p: (len(cand[p["key"]]), p["key"]))]

        levels = sorted({load[f] for c in cand.values() for f in c})
        best, best_reroutes = {}, 0
        for level in levels or [0]:
            adj = {k: _heap_order([f for f in c if load[f] <= level], load, fac) for k, c in cand.items()}
            match, reroutes = kuhn_matching(left, adj)
            if len(match) > len(best):
                best, best_reroutes = match, reroutes
            if len(match) == len(left):
                break
        total_reroutes += best_reroutes
        for key, f in best.items():
            assignment[key] = f
            load[f] += 1
        for p in open_positions:
            if p["key"] not in best:
                unfilled.append(_diagnose(p, slot_id, fac, unavailable, busy | set(best.values()), load,
                                          own_subject_policy))

    loads = {f: load[f] for f in fac}
    active_loads = [load[f] for f in fac if fac[f].active]
    stats = {
        "positions": len(positions), "filled": len(assignment), "unfilled": len(unfilled),
        "reroutes": total_reroutes,
        "min_load": min(active_loads) if active_loads else 0,
        "max_load": max(active_loads) if active_loads else 0,
        "avg_load": round(sum(active_loads) / len(active_loads), 2) if active_loads else 0,
    }
    return {"assignment": assignment, "unfilled": unfilled, "loads": loads, "stats": stats}


def _diagnose(p, slot_id, fac, unavailable, busy, load, policy):
    reasons = {"unavailable": [], "duty_limit": [], "subject_restricted": [], "busy": [], "inactive": []}
    for f, spec in sorted(fac.items(), key=lambda kv: kv[1].code):
        if not spec.active:
            reasons["inactive"].append(spec.code)
        elif (f, slot_id) in unavailable:
            reasons["unavailable"].append(spec.code)
        elif load[f] >= spec.max_duties:
            reasons["duty_limit"].append(spec.code)
        elif policy == "disallow" and p["subject_id"] in spec.subject_ids:
            reasons["subject_restricted"].append(spec.code)
        elif f in busy:
            reasons["busy"].append(spec.code)
    return {"position": p["label"], "room": p.get("room"), "slot_id": slot_id, "excluded": reasons}
