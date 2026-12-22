"""DSATUR graph colouring.

DSATUR (Brélaz, 1979) colours vertices one at a time, always picking the uncoloured vertex
with the highest *saturation degree* (number of distinct colours already used by its
neighbours). Ties are broken by the highest conflict degree and then by subject code, so
the output is fully deterministic.

``dsatur`` is generic: the caller decides which colour a vertex receives through
``choose_color``. The plain colouring (lowest available colour) gives an upper bound on
the number of slots needed; the slot-aware scheduler plugs in a callback whose colours are
real exam slots and which also checks durations, rooms and daily limits.
"""


class DsaturFailure(Exception):
    pass


def dsatur(graph, choose_color, precolored=None, on_fail=None):
    """
    graph:        ConflictGraph
    choose_color: f(vertex, forbidden_colors:set, coloring:dict) -> color or None
    precolored:   {vertex: color} fixed in advance (locked exams)
    on_fail:      f(vertex) called when choose_color returns None; the vertex is left
                  uncoloured and colouring continues so every problem can be reported.
    Returns (coloring dict, order list of vertices in the order they were coloured).
    """
    coloring = dict(precolored or {})
    order = []
    # neighbour_colors[v] = set of colours used by coloured neighbours of v
    neighbour_colors = {v: set() for v in graph.vertices}
    for v, c in coloring.items():
        for n in graph.neighbors(v):
            neighbour_colors[n].add(c)

    uncolored = set(v for v in graph.vertices if v not in coloring)
    failed = set()
    while uncolored:
        # Highest saturation, then highest degree, then smallest subject code.
        v = min(uncolored, key=lambda x: (-len(neighbour_colors[x]), -graph.degree(x), graph.codes[x], x))
        uncolored.discard(v)
        color = choose_color(v, neighbour_colors[v], coloring)
        if color is None:
            failed.add(v)
            if on_fail:
                on_fail(v)
            continue
        if color in neighbour_colors[v]:
            raise DsaturFailure(f"choose_color returned forbidden colour {color} for {v}")
        coloring[v] = color
        order.append(v)
        for n in graph.neighbors(v):
            neighbour_colors[n].add(color)
    return coloring, order


def dsatur_coloring(graph):
    """Classic DSATUR: lowest available colour. Returns (coloring, number_of_colours)."""

    def lowest(v, forbidden, _coloring):
        c = 0
        while c in forbidden:
            c += 1
        return c

    coloring, _ = dsatur(graph, lowest)
    return coloring, (max(coloring.values()) + 1 if coloring else 0)


def is_proper_coloring(graph, coloring):
    return all(coloring.get(u) != coloring.get(v) for u, v, _ in graph.edges()
               if u in coloring and v in coloring)
