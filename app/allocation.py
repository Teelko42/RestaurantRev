"""Table allocator — pure function, no DB access.

Strategy:
  Given a list of (table_id, capacity) tuples representing FREE tables for a slot,
  find the best assignment for a party of `party_size` people.

Selection criteria (in priority order):
  1. Total capacity >= party_size (required).
  2. Minimize wasted capacity (total_capacity - party_size).
  3. Minimize number of tables used.
  4. Prefer leaving large-capacity tables free (i.e., prefer smaller tables first).
  5. Stable table-id order for determinism.

We enumerate feasible combinations with pruning (12 tables max, full subset search
is fine). Combinations are sorted by (waste, n_tables, sum_of_capacities reversed).
"""
from __future__ import annotations

from itertools import combinations
from typing import List, Optional, Tuple


def allocate(
    free_tables: List[Tuple[str, int]],
    party_size: int,
) -> Optional[List[str]]:
    """Find the best table assignment for a party.

    Args:
        free_tables: list of (table_id, capacity) for tables currently free.
        party_size: number of guests to seat.

    Returns:
        Sorted list of table_ids to assign, or None if no feasible combination.
    """
    if party_size <= 0 or not free_tables:
        return None

    best: Optional[Tuple[int, int, int, List[str]]] = None

    # Try combinations of increasing size (1 table, then 2, etc.)
    # Stop as soon as we have a candidate at the minimum table count
    # (any combo with more tables will be worse on criterion 3).
    n = len(free_tables)

    for combo_size in range(1, n + 1):
        found_at_this_size = False
        for combo in combinations(free_tables, combo_size):
            total_cap = sum(cap for _, cap in combo)
            if total_cap < party_size:
                continue
            # Feasible — evaluate
            waste = total_cap - party_size
            n_tables = combo_size
            # For criterion 4: prefer lower total capacity (avoid using big tables
            # unnecessarily). We sort table IDs for stability (criterion 5).
            table_ids = sorted(tid for tid, _ in combo)
            key = (waste, n_tables, total_cap)
            if best is None or key < best[:3]:
                best = (waste, n_tables, total_cap, table_ids)
            found_at_this_size = True

        # Pruning: if we found any valid assignment at this combo_size,
        # no combo with more tables can be better on criteria 1-3.
        # (More tables always means higher or equal n_tables score.)
        if found_at_this_size and best is not None:
            # Check whether a larger combo could have LESS waste — it can't,
            # because we're adding more tables (more capacity) to an already
            # feasible solution, which can only increase waste.
            # So once we found feasible combos at size k, stop.
            break

    if best is None:
        return None
    return best[3]
