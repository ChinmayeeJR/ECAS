# ECAS algorithms

All scheduling logic lives in `app/algorithms/` as **pure Python**: no Flask and no database imports. These modules take plain dataclasses (`types.py`: `ExamSpec`, `SlotSpec`, `RoomSpec`, `StudentSpec`, `FacultySpec`) and return plain dicts. The services layer loads the inputs from the database (`services/data_loader.py`) and persists the outputs inside one transaction. Nothing is mocked or hard-coded: each schedule is computed from the current registrations, rooms, slots and faculty.

## 1. Conflict graph — `conflict_graph.py`
* Vertex = examination. Edge (a, b) exists if at least one student is registered for both. Edge weight = number of shared students.
* It is built by inverting *student → exams*. Each student contributes the pairs among their own exams, so the cost is O(Σ kᵢ²) rather than O(E²).
* Outputs include degrees, connected components, and a greedy maximum clique. The clique gives a **lower bound** on the number of slots: those exams are pairwise conflicting, so they need distinct slots. The readiness page shows it together with the graph.

## 2. Timetable: slot-aware DSATUR — `timetable_coloring.py`, `timetable_scheduler.py`
`dsatur(graph, choose_color, precolored, on_fail)` is a generic DSATUR. It repeatedly picks the uncoloured vertex with the highest **saturation** (number of distinct colours among its neighbours), breaking ties by degree and then by exam code, so it is deterministic. The *colours are real exam slots* in chronological order. A slot is feasible for an exam only if all of these hold (all hard constraints):

1. no adjacent exam already occupies the slot;
2. the exam's duration fits inside the slot;
3. no student would exceed the session's **max exams per day**;
4. the rooms still free in that slot can seat every student (Best-Fit check below, using *policy-aware usable seats*).

Strategy among feasible slots:
* **COMPACT**: earliest feasible slot (fewest days).
* **SPREAD**: maximise the minimum day-gap to already-scheduled conflicting exams, then the weighted sum of gaps, then the least-loaded slot, then the earliest.

If SPREAD fails, the scheduler retries with COMPACT and reports `fallback: true`. **Locked** exams are pre-coloured first and validated (fixed slot, duration, room fit, and no two locked conflicting exams). They are never moved. When no valid timetable exists, the result lists every unplaceable exam with the reason each slot was rejected, e.g. `conflicts with CS31 (42 students)`, `duration 180 > slot 120`, or `rooms insufficient: 150 usable seats for 179 students`. An invalid timetable is never returned as a success.

After colouring, each slot is **re-packed** with Best-Fit Decreasing (largest exam first) so that the room plan is globally tidy rather than an artefact of the colouring order.

**Complexity:** O(V² · S · R) in the worst case (V exams, S slots, R rooms). That is trivial at institutional scale: the demo session (28 exams, 12 slots, 11 rooms) generates in well under a second, including seating, invigilation and validation.

## 3. Rooms: Greedy Best-Fit — `room_allocation.py`
For an exam needing N seats over the free rooms of a slot:
1. **Largest-first until the remainder fits.** While no single free room holds the remainder, take the largest room. This gives the minimum room count, because the k largest rooms dominate any k-room set.
2. **Best fit for the remainder:** the *smallest* room that holds what is left.
3. **Waste-reduction swaps:** replace a chosen room with a smaller unused one while the total still covers N.

The worked example from the specification, checked in `tests/test_algorithms.py`: N = 130 with rooms 100/80/40 → **A(100) + C(40)**, not A + B. Students are then distributed proportionally to each room's usable seats. One room never hosts two exams in the same slot; this is enforced by a UNIQUE constraint as well.

Usable seats come from the seating policy (next section). With `enforcement = strict`, an exam that does not fit using usable seats is a scheduling failure. With `best_effort`, the scheduler may fall back to physical capacity, record the exam as *relaxed*, and validation check 15 reports it as a warning. Separation is never silently dropped.

## 4. Seating — `seating_allocation.py`
* **Seat pattern:** a room is a rows × cols grid. With same-subject gap *g*, each row uses every (g+1)-th column. `stagger_rows` shifts alternate rows so nobody sits directly in front of or behind a candidate (g = 1 gives a checkerboard). Usable = min(capacity, |pattern|).
* **Branch distribution:** students are grouped by (department, section) and interleaved round-robin before being dealt to rooms, so each room gets a proportional mix.
* **Branch separation:** inside a room, each seat takes the student from the largest remaining group that differs from the left and front neighbours (a "reorganise string" greedy). `same_branch_adjacency` counts the residual adjacencies, which become 0 whenever the mix allows it.
* Labels are row letter + column (`A01`, `C07`). The admin seat plan renders the grid. Students see their room and seat after publication.

## 5. Invigilation: Kuhn's bipartite matching with min-heap fairness — `invigilation_allocation.py`
Per slot, in chronological order:
* **Left** = positions (room allocation × position number). The number of invigilators per room comes from configurable bands, e.g. `[[30,1],[60,2],[100,3]]`, with one more per extra block of the last band beyond it.
* **Right** = faculty.
* **Edge** = eligible: active, available in the slot, below `max_duties`, not already locked elsewhere in the slot, and allowed by the **own-subject policy** (`allow`, or `disallow`: a faculty member never invigilates an exam of a subject they teach).

A matching assigns each faculty member to at most one position, so **double booking is impossible by construction**. The DB also has a UNIQUE (version, slot, faculty) constraint. Kuhn's augmenting paths re-route earlier positions instead of failing as first-come-first-served would. The implementation first tries a free faculty member (pass 1) and only then augments (pass 2), so the reported re-route count is meaningful.

**Fairness:**
* candidates are popped from a min-heap keyed on (current load, faculty code);
* the matching is tried with faculty whose load ≤ L for increasing L, which is min-max fairness per slot;
* loads carry forward across slots.

The faculty-load chart on the invigilation page shows the resulting distribution. **Locked** duties (manual assignments) are kept on regeneration. If a position cannot be filled, the diagnostics list, per position, which faculty were excluded and why (inactive, unavailable, at duty limit, subject-restricted, busy in the slot) and generation fails rather than leaving a room uncovered.

## 6. Independent clash detection — `clash_detection.py`
The validator works from a **snapshot built with its own queries** (`services/validation_service.py`). It never trusts the generator's in-memory state, and it computes required invigilators with its own copy of the rule. It runs 25 checks:

| # | Category | Check |
|---|---|---|
| 1 | timetable | No student has two examinations in the same slot |
| 2 | timetable | No examination is missing from the timetable |
| 3 | timetable | Examination duration fits the allocated slot |
| 4 | timetable | Locked examinations remain unchanged |
| 5 | timetable | No invalid slot assignments exist |
| 6 | room | No room is allocated to multiple examinations in the same slot |
| 7 | capacity | Room capacity is never exceeded |
| 8 | missing students | Every registered student is assigned a room |
| 9 | room | No duplicate room allocations exist |
| 10 | missing students | Every eligible student has exactly one seat per examination |
| 11 | seating | No two students occupy the same seat |
| 12 | capacity | No seat lies outside the room / exceeds capacity |
| 13 | seating | Seating assignments match room allocations |
| 14 | seating | No invalid or duplicate student seating records exist |
| 15 | seating | Separation rules satisfied or explicitly reported infeasible |
| 16 | faculty | No faculty member is assigned to two rooms in the same slot |
| 17 | faculty | No unavailable faculty member receives a duty |
| 18 | faculty | No faculty member exceeds the maximum duty limit |
| 19 | faculty | Subject restriction policies are respected |
| 20 | missing invigilators | Every room has its required invigilators |
| 21 | faculty | No duplicate duty allocations exist |
| 22 | system | No unscheduled examination exists |
| 23 | system | No missing student registration is silently ignored |
| 24 | system | All assignments belong to the correct examination session |
| 25 | timetable | Students do not exceed the daily examination limit |

The report holds per-category counts, every violation with the entities involved (capped at 500 for display), warnings, and statistics. A version with **any** violation cannot be saved by the generator and cannot be approved or published.

## 7. Transactional pipeline — `services/timetable_service.generate`
```
load inputs ─► schedule (DSATUR + Best-Fit) ─► insert version, entries, room allocations (flush)
           ─► seating per exam (flush) ─► Kuhn invigilation (flush)
           ─► validate from DB ─► valid?  commit  :  rollback
```
Any exception, integrity error or validation failure triggers `rollback()`. The failure is then recorded as a `GenerationRun` (with reasons and the validation report) **in a separate transaction**, and the admins are notified. The previously approved or published version is never modified. Manual changes (move exam, replace/lock duty, regenerate duties) go through the same flush → validate → commit/rollback path. Editing an APPROVED/PUBLISHED version first clones it into a new revision.
