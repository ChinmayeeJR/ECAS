"""Unit tests for the pure scheduling algorithms (no Flask, no database)."""
import random

import pytest

from app.algorithms.clash_detection import required_invigilators as rq_independent
from app.algorithms.conflict_graph import ConflictGraph
from app.algorithms.invigilation_allocation import allocate_invigilation, kuhn_matching, required_invigilators
from app.algorithms.room_allocation import allocate_slot, best_fit_rooms
from app.algorithms.seating_allocation import (
    allocate_exam_seating, same_branch_adjacency, seat_pattern, separation_violations, usable_seats,
)
from app.algorithms.timetable_coloring import dsatur_coloring, is_proper_coloring
from app.algorithms.timetable_scheduler import schedule
from app.algorithms.types import ExamSpec, FacultySpec, RoomSpec, SlotSpec, StudentSpec


def mk_slots(days, per_day=2, length=180):
    slots, sid = [], 1
    for d in range(days):
        for k in range(per_day):
            start = 9 * 60 + k * 300
            slots.append(SlotSpec(id=sid, order=sid - 1, day=738000 + d, start=start, end=start + length))
            sid += 1
    return slots


def mk_rooms(*caps):
    out = []
    for i, c in enumerate(caps):
        cols = 10
        rows = -(-c // cols)
        out.append((RoomSpec(id=i + 1, number=f"R{i + 1}", capacity=c, rows=rows, cols=cols), c))
    return out


def assert_no_student_clash(exams, assignment):
    by_student = {}
    for e in exams:
        for s in e.students:
            key = (s, assignment[e.id])
            assert key not in by_student, f"student {s} clash between {by_student[key]} and {e.code}"
            by_student[key] = e.code


# ---------------------------------------------------------------- conflict graph / DSATUR
class TestConflictGraph:
    def test_edge_weight_counts_shared_students(self):
        g = ConflictGraph({1: {1, 2, 3}, 2: {2, 3, 4}, 3: {9}}, {1: "A", 2: "B", 3: "C"})
        assert g.weight(1, 2) == 2
        assert g.weight(1, 3) == 0
        assert g.num_edges == 1
        assert g.max_exams_per_student == 2

    def test_clique_lower_bound(self):
        # one student taking 4 exams -> clique of 4
        g = ConflictGraph({i: {100, i} for i in range(1, 5)})
        assert len(g.max_clique_greedy()) == 4

    def test_dsatur_is_proper_and_deterministic(self):
        rng = random.Random(7)
        data = {i: {rng.randrange(300) for _ in range(40)} for i in range(1, 41)}
        g = ConflictGraph(data, {i: f"S{i:03d}" for i in data})
        c1, n1 = dsatur_coloring(g)
        c2, n2 = dsatur_coloring(g)
        assert is_proper_coloring(g, c1)
        assert c1 == c2 and n1 == n2

    def test_dsatur_bipartite_uses_two_colours(self):
        # even cycle of 6 exams -> 2 colours
        data = {i: {i, (i % 6) + 1} for i in range(1, 7)}
        g = ConflictGraph({i: {f"s{i}", f"s{(i % 6) + 1}"} for i in range(1, 7)})
        assert dsatur_coloring(g)[1] == 2
        assert data  # sanity


# ---------------------------------------------------------------- timetable scheduler
class TestScheduler:
    def test_two_subjects_sharing_students_never_same_slot(self):
        exams = [ExamSpec(1, "MA101", "Maths", 180, frozenset({1, 2, 3})),
                 ExamSpec(2, "PH101", "Physics", 180, frozenset({3, 4}))]
        r = schedule(exams, mk_slots(2), mk_rooms(60, 60), "compact")
        assert r["success"]
        assert r["assignment"][1] != r["assignment"][2]

    def test_large_random_conflict_graph(self):
        rng = random.Random(11)
        students = range(1, 401)
        regs = {e: set() for e in range(1, 31)}
        for s in students:
            for e in rng.sample(range(1, 31), 5):
                regs[e].add(s)
        exams = [ExamSpec(e, f"X{e:02d}", f"Exam {e}", 180, frozenset(v)) for e, v in regs.items()]
        r = schedule(exams, mk_slots(15, 2), mk_rooms(*[60] * 20), "compact")
        assert r["success"], r["failures"]
        assert len(r["assignment"]) == 30
        assert_no_student_clash(exams, r["assignment"])

    def test_insufficient_slots_reports_failure(self):
        # 3 mutually conflicting exams, only 2 slots
        exams = [ExamSpec(i, f"C{i}", "c", 120, frozenset({1})) for i in range(1, 4)]
        r = schedule(exams, mk_slots(1, 2), mk_rooms(30), "compact")
        assert not r["success"]
        assert r["failures"][0]["type"] == "unplaceable"
        reasons = " ".join(" ".join(s["reasons"]) for s in r["failures"][0]["slots"])
        assert "student clash" in reasons

    def test_locked_exam_is_preserved(self):
        exams = [ExamSpec(1, "A", "a", 120, frozenset({1, 2}), locked_slot=4),
                 ExamSpec(2, "B", "b", 120, frozenset({2, 3}))]
        r = schedule(exams, mk_slots(2, 2), mk_rooms(30), "compact")
        assert r["success"]
        assert r["assignment"][1] == 4
        assert r["assignment"][2] != 4

    def test_conflicting_locked_exams_fail_explicitly(self):
        exams = [ExamSpec(1, "A", "a", 120, frozenset({1}), locked_slot=1),
                 ExamSpec(2, "B", "b", 120, frozenset({1}), locked_slot=1)]
        r = schedule(exams, mk_slots(1, 2), mk_rooms(30, 30), "compact")
        assert not r["success"]
        assert r["failures"][0]["type"] == "locked"

    def test_duration_must_fit_slot(self):
        exams = [ExamSpec(1, "LONG", "x", 240, frozenset({1}))]
        slots = [SlotSpec(1, 0, 738000, 540, 660), SlotSpec(2, 1, 738000, 780, 1050)]  # 120 min, 270 min
        r = schedule(exams, slots, mk_rooms(30), "compact")
        assert r["success"] and r["assignment"][1] == 2

    def test_overlapping_duration_no_slot(self):
        exams = [ExamSpec(1, "LONG", "x", 240, frozenset({1}))]
        r = schedule(exams, mk_slots(2, 2, length=180), mk_rooms(30), "compact")
        assert not r["success"]
        assert "duration" in r["failures"][0]["slots"][0]["reasons"][0]

    def test_room_capacity_restriction(self):
        # two disjoint exams of 50 each, only one 60-seat room: cannot share a slot
        exams = [ExamSpec(1, "A", "a", 120, frozenset(range(50))),
                 ExamSpec(2, "B", "b", 120, frozenset(range(100, 150)))]
        r = schedule(exams, mk_slots(1, 2), mk_rooms(60), "compact")
        assert r["success"]
        assert r["assignment"][1] != r["assignment"][2]
        r2 = schedule(exams + [ExamSpec(3, "C", "c", 120, frozenset(range(200, 250)))],
                      mk_slots(1, 2), mk_rooms(60), "compact")
        assert not r2["success"]
        assert any("rooms insufficient" in " ".join(s["reasons"]) for s in r2["failures"][0]["slots"])

    def test_compact_uses_earliest_slots(self):
        exams = [ExamSpec(i, f"E{i}", "e", 120, frozenset({i})) for i in range(1, 4)]  # no conflicts
        r = schedule(exams, mk_slots(5, 2), mk_rooms(30, 30, 30), "compact")
        assert set(r["assignment"].values()) == {1}

    def test_spread_increases_gaps(self):
        # one student takes 3 exams; spread should put them on different, distant days
        exams = [ExamSpec(i, f"E{i}", "e", 120, frozenset({1})) for i in range(1, 4)]
        slots = mk_slots(6, 2)
        compact = schedule(exams, slots, mk_rooms(30), "compact")
        spread = schedule(exams, slots, mk_rooms(30), "spread")
        day = {s.id: s.day for s in slots}
        span = lambda r: max(day[s] for s in r["assignment"].values()) - min(day[s] for s in r["assignment"].values())
        assert spread["success"] and not spread["fallback"]
        assert span(spread) > span(compact)

    def test_daily_limit(self):
        exams = [ExamSpec(i, f"E{i}", "e", 120, frozenset({1})) for i in range(1, 3)]
        r = schedule(exams, mk_slots(1, 2), mk_rooms(30), "compact", max_per_day=1)
        assert not r["success"]
        r2 = schedule(exams, mk_slots(2, 2), mk_rooms(30), "compact", max_per_day=1)
        assert r2["success"]

    def test_deterministic(self):
        rng = random.Random(3)
        exams = [ExamSpec(i, f"E{i:02d}", "e", 120, frozenset(rng.sample(range(200), 30))) for i in range(1, 21)]
        a = schedule(exams, mk_slots(10), mk_rooms(40, 40, 40), "spread")
        b = schedule(exams, mk_slots(10), mk_rooms(40, 40, 40), "spread")
        assert a["assignment"] == b["assignment"] and a["room_plan"] == b["room_plan"]


# ---------------------------------------------------------------- rooms
class TestRoomAllocation:
    def test_spec_example_prefers_a_plus_c(self):
        alloc = best_fit_rooms(130, [("A", 100, "A"), ("B", 80, "B"), ("C", 40, "C")])
        assert sorted(r for r, _ in alloc) == ["A", "C"]
        assert sum(c for _, c in alloc) == 130

    def test_single_room_best_fit(self):
        alloc = best_fit_rooms(35, [("A", 100, "A"), ("B", 40, "B"), ("C", 60, "C")])
        assert alloc == [("B", 35)]

    def test_insufficient_capacity(self):
        assert best_fit_rooms(200, [("A", 100, "A"), ("B", 80, "B")]) is None

    def test_never_exceeds_capacity_and_slot_disjoint(self):
        rooms = [(f"R{i}", c, f"R{i}") for i, c in enumerate([30, 40, 60, 60, 80, 120])]
        plan, failed = allocate_slot([(1, 150, "a"), (2, 70, "b"), (3, 25, "c")], rooms)
        assert failed is None
        used = [r for alloc in plan.values() for r, _ in alloc]
        assert len(used) == len(set(used))
        caps = dict((r, c) for r, c, _ in rooms)
        for alloc in plan.values():
            for r, n in alloc:
                assert n <= caps[r]
        assert sum(n for _, n in plan[1]) == 150


# ---------------------------------------------------------------- seating
def students(n, groups=(("CSE", "A"), ("ECE", "A"), ("ME", "B"))):
    return [StudentSpec(i, f"USN{i:04d}", groups[i % len(groups)]) for i in range(n)]


class TestSeating:
    def test_pattern_gap_and_checkerboard(self):
        pos = seat_pattern(4, 6, 24, gap=1, stagger=True)
        assert len(pos) == 12
        assert separation_violations(pos, 1, True) == []

    def test_usable_seats_respect_capacity(self):
        room = RoomSpec(1, "X", capacity=20, rows=5, cols=6)
        assert usable_seats(room, {"same_subject_gap": 0}) == 20
        assert usable_seats(room, {"same_subject_gap": 1, "stagger_rows": True}) == 15

    def test_every_student_one_seat_no_duplicates(self):
        st = students(55)
        rooms = [{"key": 1, "room": RoomSpec(1, "A", 40, 5, 8), "count": 20},
                 {"key": 2, "room": RoomSpec(2, "B", 80, 8, 10), "count": 35}]
        policy = {"same_subject_gap": 1, "stagger_rows": True, "separate_branch": True, "distribute_branches": True}
        seats, _ = allocate_exam_seating(st, rooms, policy)
        assert len(seats) == 55
        assert len({s["student_id"] for s in seats}) == 55
        assert len({(s["key"], s["row"], s["col"]) for s in seats}) == 55
        for key in (1, 2):
            occ = [(s["row"] - 1, s["col"] - 1) for s in seats if s["key"] == key]
            assert separation_violations(occ, 1, True) == []

    def test_full_room(self):
        st = students(20)
        seats, _ = allocate_exam_seating(st, [{"key": 1, "room": RoomSpec(1, "A", 20, 4, 5), "count": 20}],
                                         {"same_subject_gap": 0})
        assert len(seats) == 20

    def test_insufficient_capacity_raises(self):
        with pytest.raises(ValueError):
            allocate_exam_seating(students(30), [{"key": 1, "room": RoomSpec(1, "A", 40, 5, 8), "count": 30}],
                                  {"same_subject_gap": 1, "stagger_rows": True})

    def test_branch_distribution_across_rooms(self):
        st = students(60)
        rooms = [{"key": k, "room": RoomSpec(k, f"R{k}", 60, 6, 10), "count": 20} for k in (1, 2, 3)]
        seats, _ = allocate_exam_seating(st, rooms, {"same_subject_gap": 0, "distribute_branches": True,
                                                     "separate_branch": True})
        group = {s.id: s.group for s in st}
        for k in (1, 2, 3):
            assert len({group[s["student_id"]] for s in seats if s["key"] == k}) == 3

    def test_same_branch_separation_reduces_adjacency(self):
        st = students(40, groups=(("CSE", "A"), ("ECE", "A")))
        room = [{"key": 1, "room": RoomSpec(1, "A", 40, 4, 10), "count": 40}]
        on, rep_on = allocate_exam_seating(st, room, {"same_subject_gap": 0, "separate_branch": True})
        off, rep_off = allocate_exam_seating(st, room, {"same_subject_gap": 0, "separate_branch": False})
        assert rep_on["rooms"][0]["same_branch_adjacent"] < rep_off["rooms"][0]["same_branch_adjacent"]
        assert same_branch_adjacency([], 0) == 0


# ---------------------------------------------------------------- invigilation
def fac(i, max_duties=5, subjects=(), active=True):
    return FacultySpec(i, f"F{i:02d}", f"Fac {i}", max_duties, active, None, frozenset(subjects))


def pos(slot, room, n, subject=1):
    return [{"key": (slot, room, k), "slot_id": slot, "subject_id": subject, "room": f"R{room}",
             "label": f"R{room}#{k}"} for k in range(1, n + 1)]


class TestInvigilation:
    def test_required_invigilator_bands(self):
        rules = [[30, 1], [60, 2], [100, 3]]
        for f in (required_invigilators, rq_independent):
            assert f(25, rules) == 1 and f(31, rules) == 2 and f(100, rules) == 3
            assert f(101, rules) == 4 and f(0, rules) == 0

    def test_kuhn_augmenting_path_beats_greedy(self):
        # p1 can use A or B, p2 only A. Greedy p1->A would strand p2; Kuhn reroutes p1->B.
        match, reroutes = kuhn_matching(["p1", "p2"], {"p1": ["A", "B"], "p2": ["A"]})
        assert match == {"p1": "B", "p2": "A"}
        assert reroutes == 1

    def test_no_double_booking_and_availability(self):
        positions = pos(1, 1, 2) + pos(1, 2, 1) + pos(2, 1, 2)
        faculty = [fac(i) for i in range(1, 5)]
        r = allocate_invigilation(positions, faculty, [1, 2], unavailable={(1, 1)})
        assert not r["unfilled"]
        slot1 = [f for k, f in r["assignment"].items() if k[0] == 1]
        assert len(slot1) == len(set(slot1))
        assert 1 not in slot1

    def test_duty_limit(self):
        positions = pos(1, 1, 1) + pos(2, 1, 1) + pos(3, 1, 1)
        r = allocate_invigilation(positions, [fac(1, max_duties=2)], [1, 2, 3], set())
        assert r["stats"]["filled"] == 2
        assert r["unfilled"][0]["excluded"]["duty_limit"] == ["F01"]

    def test_own_subject_restriction(self):
        positions = pos(1, 1, 1, subject=7)
        r = allocate_invigilation(positions, [fac(1, subjects={7}), fac(2)], [1], set(), "disallow")
        assert list(r["assignment"].values()) == [2]
        r2 = allocate_invigilation(positions, [fac(1, subjects={7})], [1], set(), "disallow")
        assert r2["unfilled"][0]["excluded"]["subject_restricted"] == ["F01"]

    def test_insufficient_faculty(self):
        r = allocate_invigilation(pos(1, 1, 3), [fac(1), fac(2)], [1], set())
        assert r["stats"]["unfilled"] == 1

    def test_workload_fairness(self):
        positions = []
        for s in range(1, 11):
            positions += pos(s, 1, 2)
        faculty = [fac(i, max_duties=10) for i in range(1, 6)]
        r = allocate_invigilation(positions, faculty, list(range(1, 11)), set())
        assert r["stats"]["max_load"] - r["stats"]["min_load"] <= 1
        assert r["stats"]["filled"] == 20

    def test_locked_assignment_kept(self):
        positions = pos(1, 1, 2)
        r = allocate_invigilation(positions, [fac(1), fac(2), fac(3)], [1], set(), locked={(1, 1, 1): 3})
        assert r["assignment"][(1, 1, 1)] == 3
        assert r["assignment"][(1, 1, 2)] != 3
