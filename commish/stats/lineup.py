"""Optimal lineup search with Sleeper flex-slot eligibility.

The search is an exact branch-and-bound over slot assignments. Lineups are tiny
(at most a dozen starting slots and a couple dozen rostered players), so an exact
search is cheap and avoids the greedy-by-slot mistakes that flex slots invite.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

FLEX_ELIGIBILITY: dict[str, frozenset[str]] = {
    "FLEX": frozenset({"RB", "WR", "TE"}),
    "WRRB_FLEX": frozenset({"RB", "WR"}),
    "REC_FLEX": frozenset({"WR", "TE"}),
    "SUPER_FLEX": frozenset({"QB", "RB", "WR", "TE"}),
    "IDP_FLEX": frozenset({"DL", "LB", "DB"}),
}
NON_STARTING_SLOTS = frozenset({"BN", "IR", "TAXI"})
EMPTY_STARTER_IDS = frozenset({"", "0"})

_EPSILON = 1e-9


def slot_positions(slot: str) -> frozenset[str]:
    """Positions a slot accepts; non-flex slots accept exactly their own name."""
    return FLEX_ELIGIBILITY.get(slot, frozenset({slot}))


def slot_accepts(slot: str, positions: Iterable[str]) -> bool:
    return not slot_positions(slot).isdisjoint(positions)


def starting_slots(slots: Iterable[str]) -> list[str]:
    return [slot for slot in slots if slot not in NON_STARTING_SLOTS]


@dataclass(frozen=True)
class LineupResult:
    total: float
    assignment: tuple[tuple[str, str | None], ...]  # (slot, player_id or None) per starting slot, in order

    @property
    def player_ids(self) -> list[str]:
        return [pid for _, pid in self.assignment if pid is not None]


def optimal_lineup(
    slots: Iterable[str],
    players_points: Mapping[str, float],
    eligible_positions_by_player: Mapping[str, Iterable[str]],
) -> LineupResult:
    """Best achievable starting total given the slot list and each player's eligible positions.

    Bench/IR/taxi slots are ignored. A slot may stay empty (worth 0), so players with
    non-positive points are never chosen. Players missing from
    ``eligible_positions_by_player`` are skipped.
    """
    active = starting_slots(slots)
    eligible = {pid: frozenset(pos) for pid, pos in eligible_positions_by_player.items()}
    candidates: list[list[str]] = []
    for slot in active:
        pool = [
            pid
            for pid, pts in players_points.items()
            if pts > _EPSILON and pid in eligible and slot_accepts(slot, eligible[pid])
        ]
        pool.sort(key=lambda pid: (-players_points[pid], pid))
        candidates.append(pool)

    order = sorted(range(len(active)), key=lambda i: (len(candidates[i]), i))
    best_total = 0.0
    best_assignment: dict[int, str] = {}
    used: set[str] = set()
    assignment: dict[int, str] = {}

    def upper_bound(position: int, total: float) -> float:
        bound = total
        for slot_index in order[position:]:
            for pid in candidates[slot_index]:
                if pid not in used:
                    bound += players_points[pid]
                    break
        return bound

    def search(position: int, total: float) -> None:
        nonlocal best_total, best_assignment
        if position == len(order):
            if total > best_total + _EPSILON:
                best_total = total
                best_assignment = dict(assignment)
            return
        if upper_bound(position, total) <= best_total + _EPSILON:
            return
        slot_index = order[position]
        for pid in candidates[slot_index]:
            if pid in used:
                continue
            used.add(pid)
            assignment[slot_index] = pid
            search(position + 1, total + players_points[pid])
            del assignment[slot_index]
            used.discard(pid)
        search(position + 1, total)

    search(0, 0.0)
    pairs = tuple((slot, best_assignment.get(i)) for i, slot in enumerate(active))
    return LineupResult(total=round(best_total, 2), assignment=pairs)


def starters_total(starters: Iterable[str | None], players_points: Mapping[str, float]) -> float:
    """Sum of the actual starters' points; empty slots ("0") and unknown players count 0."""
    total = 0.0
    for pid in starters:
        if pid and pid not in EMPTY_STARTER_IDS:
            total += float(players_points.get(pid, 0.0))
    return round(total, 2)


def points_left_on_bench(optimal_total: float, actual_total: float) -> float:
    return max(0.0, round(optimal_total - actual_total, 2))
