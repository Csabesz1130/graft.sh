"""Finite two-client specification, independent of SQL, one window and one tenant."""

from itertools import product

NEXT = {
    "new": ("held",),
    "held": ("sent", "released"),
    "sent": ("unknown", "done", "released"),
    "unknown": ("done", "released"),
}
DEBIT = {"held", "sent", "unknown", "done"}


def explore(amounts, limit, *, broken=False):
    initial = ("new",) * len(amounts)
    todo, visited = [(initial, [])], {initial}
    while todo:
        state, trace = todo.pop(0)
        used = sum(a for a, s in zip(amounts, state, strict=True) if s in DEBIT)
        if used > limit:
            return trace
        for i, current in enumerate(state):
            for target in NEXT.get(current, ()):
                if target == "held" and amounts[i] + (0 if broken else used) > limit:
                    continue
                new = (*state[:i], target, *state[i + 1 :])
                if new not in visited:
                    visited.add(new)
                    todo.append((new, [*trace, (i, target)]))
    return None


if __name__ == "__main__":
    for pair in product(range(1, 4), repeat=2):
        if explore(pair, 3):
            raise SystemExit("unexpected breach")
    print({"pairs": 9, "no_reservation_witness": explore((2, 2), 3, broken=True)})
