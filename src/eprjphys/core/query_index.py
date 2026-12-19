"""Small deterministic result pages and reusable inverted indexes for project reads."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from typing import Any

DEFAULT_PAGE_SIZE = 16
ROW_BUDGET_BYTES = 3072


class PostingIndex:
    """Map field values to positions in one immutable, naturally ordered directory."""

    def __init__(self, size: int):
        self.size = size
        self._positions: dict[str, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))

    def add(self, field: str, value: str, pos: int) -> None:
        self._positions[field][value].add(pos)

    def select(self, **filters: Iterable[str]) -> Sequence[int]:
        """OR alternatives within one field, AND fields. A miss must not grow the index."""
        matches = []
        for field, choices in filters.items():
            index = self._positions.get(field, {})
            groups = [index.get(key, set()) for key in choices]
            if groups:
                matches.append(groups[0] if len(groups) == 1 else set.union(*groups))
        if not matches:
            return range(self.size)
        if len(matches) == 1:
            return sorted(matches[0])
        matches.sort(key=len)
        return sorted(set.intersection(*matches))


def search_text(value: str | None) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("search must be a non-empty string.")
    return value.casefold().strip()


def _size(row: Any) -> int:
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def compact_titles(out: dict) -> None:
    """Bound repeated headings. Retain both ends to distinguish version suffixes."""
    for field, values, key in (
        ("board_name", out, "board_name"),
        ("after_board_name", out, "after_board_name"),
        ("project_name", out, "project_name"),
        ("project_digest.project_name", out.get("project_digest", {}), "project_name"),
    ):
        value = values.get(key)
        if isinstance(value, str) and _size(value) > 256:
            values[key] = value[:24] + "…" + value[-12:]
            out.setdefault("clipped_fields", []).append(field)


def finish_page(result: dict, *, full: bool, csv_writer: Callable[..., str] | None = None) -> dict:
    """Cover the complete encoded response including labels, notes and CSV escapes."""
    rows = result["rows"]
    if csv_writer:
        columns = result.pop("columns")
        result.pop("rows")

    def render(chunk):
        if csv_writer:
            result["csv"] = csv_writer(chunk, columns=columns)
        else:
            result["rows"] = chunk

    render(rows)
    if full:
        return result
    compact_titles(result)
    # Leave room for the MCP handles, selected PCB scope and continuation flags.
    budget = 4096 - 128
    if _size(result) <= budget:
        return result
    # Quoted CSV strings expand twice, once for CSV and once for JSON. A large
    # header may also use the last few bytes of the ordinary row allowance.
    page = result["page"]
    lo, hi = 0, len(rows)
    while lo + 1 < hi:
        n = (lo + hi) // 2
        render(rows[:n])
        if _size(result) <= budget:
            lo = n
        else:
            hi = n
    if lo:
        render(rows[:lo])
    elif rows:
        render([_clip_row(rows[0])])
        page["clipped_text"] = True
        lo = 1
    end = page["offset"] + lo
    page.update(returned=lo, next_offset=end if end < page["total"] else None)
    if _size(result) > 4096 - 96:
        raise ValueError("Directory metadata exceeds one page. Use full detail for this page.")
    return result


def _clip_row(row):
    def clip(value):
        if isinstance(value, str) and len(value) > 32:
            return value[:32] + "…"
        # Layer names and keepout flags can also contain long user-defined text.
        if isinstance(value, list) and _size(value) > 256:
            return [clip(value[0]), "…"] if len(value) > 1 else [clip(value[0])]
        return value

    return [clip(value) for value in row]


def validate_page(offset: int, limit: int):
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer.")
    if type(limit) is not int or not 1 <= limit <= 2000:
        raise ValueError("Page size must be an integer from 1 to 2000.")


def table_page(
    view: str,
    columns: str,
    total: int,
    row_at: Callable[[int], list],
    *,
    offset: int = 0,
    limit: int = DEFAULT_PAGE_SIZE,
    full: bool = False,
    projection: list[str] | None = None,
) -> dict[str, Any]:
    """Build only the requested rows. The cursor advances by actual rows, never by limit."""
    validate_page(offset, limit)
    names = columns.split()
    indices = None
    if projection is not None:
        if (
            not isinstance(projection, list)
            or not 1 <= len(projection) <= len(names)
            or any(not isinstance(k, str) or k not in names for k in projection)
            or len(set(projection)) != len(projection)
        ):
            raise ValueError(f"Choose distinct columns for {view} from: {columns}.")
        indices = [names.index(k) for k in projection]
        names = list(projection)
    rows: list[list] = []
    clipped = False
    used = 0
    for i in range(offset, min(total, offset + limit)):
        row = row_at(i)
        if indices is not None:
            row = [row[j] for j in indices]
        if not full:
            size = _size(row) + 1
            if used + size > ROW_BUDGET_BYTES:
                if rows:
                    break
                # A single pathological text field must not stall paging or flood the model.
                row = _clip_row(row)
                clipped = True
                rows.append(row)
                break
            used += size
        rows.append(row)
    end = offset + len(rows)
    page = dict(
        total=total, offset=offset, returned=len(rows), next_offset=end if end < total else None
    )
    if clipped:
        page["clipped_text"] = True
    return dict(view=view, columns=names, rows=rows, page=page)
