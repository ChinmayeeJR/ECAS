"""Conflict graph construction.

Vertices are examinations. An undirected edge (u, v) exists when at least one student is
registered for both u and v; its weight is the number of shared students. Two adjacent
examinations must never share a time slot.
"""
from collections import defaultdict
from itertools import combinations


class ConflictGraph:
    def __init__(self, exam_students, codes=None):
        """
        exam_students: {exam_id: iterable of student ids}
        codes:         {exam_id: subject code} for deterministic ordering (defaults to str(id)).
        """
        self.vertices = sorted(exam_students)
        self.codes = {v: (codes or {}).get(v, str(v)) for v in self.vertices}
        self.students = {v: frozenset(exam_students[v]) for v in self.vertices}
        self.adj = {v: {} for v in self.vertices}

        # Invert registrations: student -> exams. Each student contributes one edge per pair
        # of their exams, so construction is O(sum_k k^2) over students' exam counts instead
        # of O(V^2 * students) pairwise set intersections.
        by_student = defaultdict(list)
        for v in self.vertices:
            for s in self.students[v]:
                by_student[s].append(v)
        self.max_exams_per_student = 0
        self.student_exam_count = {}
        for s, exams in by_student.items():
            self.student_exam_count[s] = len(exams)
            self.max_exams_per_student = max(self.max_exams_per_student, len(exams))
            for u, v in combinations(sorted(exams), 2):
                self.adj[u][v] = self.adj[u].get(v, 0) + 1
                self.adj[v][u] = self.adj[v].get(u, 0) + 1

    # ---- basic queries -------------------------------------------------------------
    def neighbors(self, v):
        return self.adj[v]

    def degree(self, v):
        return len(self.adj[v])

    def weighted_degree(self, v):
        return sum(self.adj[v].values())

    def weight(self, u, v):
        return self.adj[u].get(v, 0)

    def edges(self):
        """Sorted list of (u, v, weight) with u < v."""
        return sorted((u, v, w) for u in self.vertices for v, w in self.adj[u].items() if u < v)

    @property
    def num_edges(self):
        return sum(len(n) for n in self.adj.values()) // 2

    @property
    def total_students(self):
        return len(self.student_exam_count)

    def density(self):
        n = len(self.vertices)
        return (2 * self.num_edges / (n * (n - 1))) if n > 1 else 0.0

    def components(self):
        seen, comps = set(), []
        for v in self.vertices:
            if v in seen:
                continue
            stack, comp = [v], []
            seen.add(v)
            while stack:
                x = stack.pop()
                comp.append(x)
                for y in self.adj[x]:
                    if y not in seen:
                        seen.add(y)
                        stack.append(y)
            comps.append(sorted(comp))
        return comps

    def max_clique_greedy(self):
        """A large clique (lower bound on slots needed), found greedily from every vertex.

        Exact max-clique is NP-hard; a greedy expansion from each start vertex (neighbours
        taken by descending degree) is fast and, combined with "most exams taken by one
        student" (always a clique), gives a sound lower bound for the readiness report.
        """
        best = []
        for start in self.vertices:
            clique = [start]
            candidates = sorted(self.adj[start], key=lambda x: (-self.degree(x), self.codes[x]))
            for c in candidates:
                if all(c in self.adj[m] for m in clique):
                    clique.append(c)
            if len(clique) > len(best):
                best = clique
        return sorted(best, key=lambda x: self.codes[x])

    def to_dict(self):
        return {
            "nodes": [{"id": v, "code": self.codes[v], "students": len(self.students[v]),
                       "degree": self.degree(v)} for v in self.vertices],
            "edges": [{"source": u, "target": v, "weight": w} for u, v, w in self.edges()],
        }
