"""Arrange glyph packs for a batch of exhibition labels.

The problem is small and exact: at most eight complete labels, at most eight
distinct glyphs (a face and codepoint pair) and four cabinet slots.  A pack
holds glyphs of one face only.  A label claims whole packs, at most two, and
the claimed packs together carry every glyph of its fallback assignment.  A
pack may also carry glyphs the claimant does not need, but only glyphs of a
face the claimant selected; the face licence covers those glyphs too.  The
same glyph may sit in several packs.

Two costs drive the choice:

* stored copies - every glyph copy in the cabinet; a glyph placed in two packs
  occupies two copies;
* heaviest fetch - the largest number of copies a visitor receives when
  opening any one label, counting every copy in the claimed packs.

The keeper wants cabinet room, the visitor wants the heaviest label to fetch
less.  The service first stores as few copies as possible and then keeps the
heaviest fetch smallest.  It searches every placement that stays inside the
cabinet, so a returned layout is never beaten on one cost without spending more
on the other.  Duplicating a glyph costs a copy, but it can let two labels share
different pairs of packs and so pull the heaviest fetch down; that trade-off is
exactly what the search decides.

Packs carried over from an earlier order keep their slot and copies.  A pack
whose face and glyphs are still licensed may be shared by a later claimant; the
other carried packs keep occupying their slot and copies but are never claimed
again.
"""

from dataclasses import dataclass, field
from itertools import combinations

MAX_SLOTS = 4
MAX_GLYPHS = 8


@dataclass(frozen=True, slots=True)
class Pack:
    pack: str | None
    face: str
    glyphs: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Plan:
    packs: tuple[Pack, ...]
    claims: dict = field(default_factory=dict)
    storage: int = 0
    max_fetch: int = 0

    def signature(self):
        return (self.storage, self.max_fetch, len(self.packs),
                tuple((pack.pack or "", pack.face, pack.glyphs) for pack in self.packs),
                tuple(sorted((label, tuple(claim)) for label, claim in self.claims.items())))


def plan(labels, limits, fixed=(), served=None):
    """Return the cheapest feasible layout, or ``None`` when nothing fits.

    ``labels`` are complete labels still waiting for packs; each provides
    ``id`` and ``glyphs`` (face -> codepoints).  ``limits`` provides ``slots``,
    ``copies`` (cabinet capacity) and ``visitor`` (copies per label).  ``fixed``
    lists packs that already occupy the cabinet; each provides ``pack`` (its
    identifier), ``face``, ``glyphs`` and ``shareable`` (default true).
    ``served`` maps labels already served to the copies they fetched.
    """
    slots = int(limits["slots"])
    capacity = int(limits["copies"])
    visitor = int(limits["visitor"])
    if slots < 0 or capacity < 0 or visitor < 1:
        return None

    carried = [Pack(item.get("pack"), str(item["face"]),
                    tuple(sorted(int(point) for point in item["glyphs"])))
               for item in fixed]
    shareable = [bool(item.get("shareable", True)) for item in fixed]
    served = {str(label): int(count) for label, count in (served or {}).items()}
    if len(carried) > slots:
        return None
    fixed_storage = sum(len(pack.glyphs) for pack in carried)
    if fixed_storage > capacity or any(count > visitor for count in served.values()):
        return None

    pending = []
    for label in labels:
        glyphs = {str(face): frozenset(int(point) for point in points)
                  for face, points in label["glyphs"].items() if points}
        if not glyphs:
            continue
        pending.append({"id": str(label["id"]), "faces": frozenset(glyphs),
                        "needed": frozenset((face, point) for face, points in glyphs.items()
                                            for point in points)})
    if not pending:
        return None
    needed = frozenset().union(*(label["needed"] for label in pending))
    if len(needed) > MAX_GLYPHS:
        return None

    supplied = set()
    for pack, usable in zip(carried, shareable):
        if usable:
            supplied.update((pack.face, point) for point in pack.glyphs)
    glyphs = sorted(needed)
    free = slots - len(carried)
    floor = fixed_storage + len([glyph for glyph in glyphs if glyph not in supplied])
    if floor > capacity:
        return None

    for budget in range(floor, capacity + 1):
        found = _search(glyphs, supplied, free, budget, carried, shareable, pending,
                        served, capacity, visitor)
        if found is not None:
            return found
    return None


def _search(glyphs, supplied, free, budget, carried, shareable, pending, served,
            capacity, visitor):
    best = {"plan": None}
    faces = [face for face, _ in glyphs]
    placements = []  # per glyph: tuple of new pack indices

    def leaf():
        new_packs = []
        for number in range(_used[0]):
            points = [point for position, chosen in enumerate(placements)
                      if chosen and number in chosen
                      for point in [glyphs[position][1]]]
            face = next(faces[position] for position, chosen in enumerate(placements)
                        if chosen and number in chosen)
            new_packs.append((face, tuple(sorted(points))))
        packs = list(carried) + [Pack(None, face, points) for face, points in new_packs]
        sizes = [len(pack.glyphs) for pack in packs]
        claims = {}
        worst = max(served.values(), default=0)
        for label in pending:
            choices = [index for index, pack in enumerate(packs)
                       if pack.face in label["faces"]
                       and (index >= len(carried) or shareable[index])]
            pick = None
            for size in (1, 2):
                for option in combinations(choices, size):
                    covered = set()
                    for index in option:
                        covered.update((packs[index].face, point)
                                       for point in packs[index].glyphs)
                    if not label["needed"] <= covered:
                        continue
                    key = (sum(sizes[index] for index in option), option)
                    if pick is None or key < pick:
                        pick = key
            if pick is None:
                return
            claims[label["id"]] = pick[1]
            worst = max(worst, pick[0])
        if worst > visitor:
            return
        candidate = Plan(tuple(packs), claims, sum(sizes), worst)
        if best["plan"] is None or candidate.signature() < best["plan"].signature():
            best["plan"] = candidate

    def walk(position, used, copies):
        if best["plan"] is not None and copies + (len(glyphs) - position) > best["plan"].storage:
            return
        if copies > budget:
            return
        if position == len(glyphs):
            _used[0] = used
            leaf()
            return
        glyph = glyphs[position]
        # A glyph joins packs already started and may also open one or more
        # fresh packs; fresh numbers are handed out in order of first use.
        reused = list(range(used))
        options = []
        for extra in range(0, free - used + 1):
            fresh = tuple(range(used, used + extra))
            for size in range(0, len(reused) + 1):
                for part in combinations(reused, size):
                    option = tuple(sorted(part + fresh))
                    if option:
                        options.append(option)
        if glyph in supplied:
            options.append(())
        for option in options:
            placements.append(option)
            walk(position + 1, used + sum(1 for index in option if index >= used),
                 copies + len(option))
            placements.pop()

    _used = [0]
    walk(0, 0, 0)
    return best["plan"]
