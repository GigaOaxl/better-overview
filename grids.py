"""Snap-grid layout math producing tmux layout strings without invoking tmux."""
from __future__ import annotations

PRESETS: frozenset[str] = frozenset({
    "tiled",
    "even-horizontal",
    "even-vertical",
    "main-horizontal",
    "main-vertical",
})

# Columns from left to right: (relative width weight, vertical pane slots)
GRIDS: dict[str, list[tuple[int, int]]] = {
    "full": [(1, 1)],
    "half": [(1, 1), (1, 1)],
    "left-wide": [(2, 1), (1, 1)],
    "right-wide": [(1, 1), (2, 1)],
    "thirds": [(1, 1), (1, 1), (1, 1)],
    "center": [(1, 1), (2, 1), (1, 1)],
    "main-left": [(3, 1), (2, 2)],
    "main-right": [(2, 2), (3, 1)],
    "quad": [(1, 2), (1, 2)],
    "sixer": [(1, 2), (1, 2), (1, 2)],
    "nine": [(1, 3), (1, 3), (1, 3)],
}

CHECKSUM_MASK = 0xFFFF
CHECKSUM_ROTATE_SHIFT = 15
MIN_CELL_SIZE = 1


def is_known_layout(name: str) -> bool:
    return name in GRIDS or name in PRESETS


def split_weighted(total_size: int, weights: list[int]) -> list[int]:
    weight_sum = sum(weights)
    sizes = [max(MIN_CELL_SIZE, total_size * weight // weight_sum) for weight in weights]
    remainder_order = sorted(
        range(len(weights)),
        key=lambda idx: -(total_size * weights[idx] % weight_sum),
    )

    cursor = 0
    while sum(sizes) < total_size:
        sizes[remainder_order[cursor % len(remainder_order)]] += 1
        cursor += 1

    while sum(sizes) > total_size:
        largest_index = max(range(len(sizes)), key=sizes.__getitem__)
        sizes[largest_index] -= 1

    return sizes


def plan(name: str, pane_count: int) -> tuple[list[int], list[int]]:
    column_pane_counts: list[int] = []
    column_weights: list[int] = []
    remaining = pane_count

    for weight, slot_capacity in GRIDS[name]:
        assigned = min(slot_capacity, remaining)
        if assigned == 0:
            break
        column_pane_counts.append(assigned)
        column_weights.append(weight)
        remaining -= assigned

    column_pane_counts[-1] += remaining
    return column_pane_counts, column_weights


def layout_checksum(body: str) -> str:
    # tmux expects a 16-bit rotating checksum prefix on custom layout strings.
    acc = 0
    for char in body:
        acc = (acc >> 1) + ((acc & 1) << CHECKSUM_ROTATE_SHIFT)
        acc = (acc + ord(char)) & CHECKSUM_MASK
    return f"{acc:04x}"


def layout(name: str, pane_count: int, total_width: int, total_height: int) -> str:
    column_counts, column_weights = plan(name, pane_count)
    column_count = len(column_counts)
    column_widths = split_weighted(total_width - (column_count - 1), column_weights)

    pane_index_iter = iter(range(pane_count))
    offset_x = 0
    rendered_columns: list[str] = []

    for count_in_col, col_width in zip(column_counts, column_widths):
        pane_heights = split_weighted(total_height - (count_in_col - 1), [1] * count_in_col)
        offset_y = 0
        leaves: list[str] = []

        for pane_height in pane_heights:
            leaves.append(f"{col_width}x{pane_height},{offset_x},{offset_y},{next(pane_index_iter)}")
            offset_y += pane_height + 1

        if count_in_col == 1:
            rendered_columns.append(leaves[0])
        else:
            rendered_columns.append(f"{col_width}x{total_height},{offset_x},0[{','.join(leaves)}]")
        offset_x += col_width + 1

    if column_count == 1:
        body = rendered_columns[0]
    else:
        body = f"{total_width}x{total_height},0,0{{{','.join(rendered_columns)}}}"
    return f"{layout_checksum(body)},{body}"
