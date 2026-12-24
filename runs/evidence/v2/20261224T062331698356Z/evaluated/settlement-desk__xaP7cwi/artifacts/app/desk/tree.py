"""Evidence report helpers."""

from __future__ import annotations


def options_map(book, pools):
    """Every distinct feasible batch set per included deposit."""
    out = {}
    for pool in pools:
        for row_index, row in enumerate(pool.rows):
            seen = []
            mark = set()
            for ids in pool.option_batches[row_index]:
                key = tuple(sorted(ids))
                if key in mark:
                    continue
                mark.add(key)
                seen.append(list(key))
            seen.sort()
            out[row["id"]] = seen
    return out
