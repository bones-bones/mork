"""Diff Hellfall catalog against unapproved Hellscube sheets; apply Hellfall → sheet.

Tabs (default: both unapproved):
  - Database (Unapproved)
  - Tokens Database (Unapproved)

Default is dry-run: prints HF→sheet diffs and what a reverse (sheet→HF) sync
would change. Pass ``--apply`` to write HF→sheet: fill empty sheet cells from
Hellfall, merge tags into col V, and replace differing **set** codes. Other
conflicting non-empty cells stay log-only unless ``--overwrite-conflicts``.

Run from repo root::

  python scripts/sync_hellfall_catalog_to_sheets.py
  python scripts/sync_hellfall_catalog_to_sheets.py --limit 50
  python scripts/sync_hellfall_catalog_to_sheets.py --max-diffs 20
  python scripts/sync_hellfall_catalog_to_sheets.py --tabs unapproved
  python scripts/sync_hellfall_catalog_to_sheets.py --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

# ANSI colors for terminal diffs (disabled when not a TTY, NO_COLOR, or --no-color)
_USE_COLOR = False
_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_BLUE = "\033[34m"
_MAGENTA = "\033[35m"
_CYAN = "\033[36m"


def _c(code: str, text: str) -> str:
    if not _USE_COLOR:
        return text
    return f"{code}{text}{_RESET}"


def _enable_color(*, force_off: bool = False) -> None:
    global _USE_COLOR
    if force_off or os.environ.get("NO_COLOR"):
        _USE_COLOR = False
        return
    _USE_COLOR = sys.stdout.isatty()

import mork_repo_root  # noqa: F401
from gspread import Cell, Worksheet
from gspread.exceptions import APIError

import hc_constants
from database_cache.catalog_cache import (
    DEFAULT_CATALOG_URL,
    DEFAULT_SETS_URL,
    catalog_to_cache,
)
from shared_vars import googleClient

# --- column maps (1-based) -------------------------------------------------

# Database (Unapproved)
UA_HCID, UA_NAME, UA_IMAGE, UA_CREATORS, UA_SET = 1, 2, 3, 4, 5
UA_TAGS, UA_AO, UA_UUID, UA_ORACLE = 22, 23, 54, 55

# Database (approved) — fields we know exist in print scripts
AP_HCID, AP_NAME, AP_IMAGE, AP_SET = 1, 2, 3, 5

# Tokens Database (Unapproved)
TK_NAME, TK_IMAGE, TK_CREATOR, TK_COLLECTOR, TK_UUID, TK_ORACLE = 1, 2, 8, 10, 12, 13

TAB_ALIASES = {
    "unapproved": hc_constants.DATABASE_UNAPPROVED,
    "approved": "Database",
    "tokens": hc_constants.TOKEN_UNAPPROVED,
    "tokens-unapproved": hc_constants.TOKEN_UNAPPROVED,
}


@dataclass
class FieldChange:
    field: str
    col: int
    current: str
    proposed: str
    apply: bool  # False = log-only (conflict / format-sensitive)
    kind: str = "fill"  # fill | conflict | merge | replace


@dataclass
class ReverseOp:
    kind: str  # would_add_to_hf | would_remove_from_hf | postcard
    detail: str


@dataclass
class RowDiff:
    tab: str
    row: int
    match_key: str
    card_id: str
    name: str
    forward: list[FieldChange] = field(default_factory=list)
    reverse: list[ReverseOp] = field(default_factory=list)


def _column_letter(n: int) -> str:
    if n < 1:
        raise ValueError("column must be >= 1")
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _normalize_set(value: str) -> str:
    return (value or "").strip().replace("_", ".")


def _cell(row: list[str], col_1based: int) -> str:
    i = col_1based - 1
    if i < 0 or i >= len(row):
        return ""
    return str(row[i] or "").strip()


def _parse_tags(raw: str) -> list[str]:
    """Split tags on ``;`` or ``,``, but never on commas inside ``note<...>``."""
    if not raw or not str(raw).strip():
        return []
    parts: list[str] = []
    buf: list[str] = []
    depth = 0  # <angle-bracket> nesting for notes
    for ch in str(raw):
        if ch == "<":
            depth += 1
            buf.append(ch)
        elif ch == ">":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch in ";," and depth == 0:
            t = "".join(buf).strip()
            if t and t not in parts:
                parts.append(t)
            buf = []
        else:
            buf.append(ch)
    t = "".join(buf).strip()
    if t and t not in parts:
        parts.append(t)
    return parts


def _hf_tag_list(hf_tags: Any) -> list[str]:
    if isinstance(hf_tags, list):
        return [str(t).strip() for t in hf_tags if str(t).strip()]
    if hf_tags:
        return _parse_tags(str(hf_tags))
    return []


def _tag_separator(sheet_raw: str) -> str:
    """Prefer the sheet's existing delimiter (``;`` is common on unapproved)."""
    raw = sheet_raw or ""
    if ";" in raw and ("," not in raw or raw.count(";") >= raw.count(",")):
        return ";"
    return ", "


def _format_tags(tags: list[str], *, sep: str) -> str:
    if sep == ";":
        return ";".join(tags)
    return ", ".join(tags)


def _merge_tags(sheet_raw: str, hf_tags: Any, *, overwrite: bool) -> str:
    hf_list = _hf_tag_list(hf_tags)
    sep = _tag_separator(sheet_raw)
    if overwrite:
        return _format_tags(hf_list, sep=sep)
    sheet_list = _parse_tags(sheet_raw)
    seen = {t.lower(): t for t in sheet_list}
    for t in hf_list:
        if t.lower() not in seen:
            sheet_list.append(t)
            seen[t.lower()] = t
    return _format_tags(sheet_list, sep=sep)


def _reverse_tag_ops(sheet_tags_after_forward: str, hf_tags: Any) -> list[ReverseOp]:
    """Sheet→HF tag ops assuming forward HF→sheet tag merge/replace already applied."""
    hf_tag_set = {t.lower(): t for t in _hf_tag_list(hf_tags)}
    sheet_tag_set = {t.lower(): t for t in _parse_tags(sheet_tags_after_forward)}
    ops: list[ReverseOp] = []
    for key, label in sheet_tag_set.items():
        if key not in hf_tag_set:
            ops.append(ReverseOp(kind="would_add_to_hf", detail=label))
    for key, label in hf_tag_set.items():
        if key not in sheet_tag_set:
            ops.append(ReverseOp(kind="would_remove_from_hf", detail=label))
    return ops


def _google_call_with_retry(fn: Callable[[], Any], *, attempts: int = 6) -> Any:
    delay = 2.0
    last: Exception | None = None
    for _ in range(attempts):
        try:
            return fn()
        except APIError as e:
            last = e
            msg = str(e).lower()
            if "429" not in msg and "quota" not in msg and "503" not in msg:
                raise
            time.sleep(delay)
            delay = min(delay * 1.8, 60.0)
    assert last is not None
    raise last


def _fetch_json(url: str, *, timeout: float = 120.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": hc_constants.USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_catalog(catalog_url: str, sets_url: str) -> dict[str, dict[str, Any]]:
    print(f"[sync] fetching catalog {catalog_url}")
    catalog_data = _fetch_json(catalog_url)
    if not isinstance(catalog_data, dict):
        raise SystemExit("catalog_invalid: not an object")
    if "idMap" in catalog_data:
        print(f"[sync] pre-built cache ({len(catalog_data.get('idMap', {}))} cards)")
        return catalog_data  # type: ignore[return-value]
    cards = catalog_data.get("data")
    if not isinstance(cards, list):
        raise SystemExit("catalog_invalid: missing data list")
    print(f"[sync] fetching sets {sets_url}")
    sets_data = _fetch_json(sets_url)
    sets = sets_data.get("data") if isinstance(sets_data, dict) else None
    if not isinstance(sets, list):
        raise SystemExit("sets_invalid: missing data list")
    cache = catalog_to_cache(cards, sets=sets)
    print(f"[sync] built cache: {len(cache.get('idMap', {}))} cards")
    return cache


def _unwrap_map(raw: Any) -> dict[str, Any]:
    """catalog_to_cache wraps some maps in a 1-tuple; tolerate both shapes."""
    if isinstance(raw, tuple) and len(raw) == 1 and isinstance(raw[0], dict):
        return raw[0]
    if isinstance(raw, dict):
        return raw
    return {}


@dataclass
class CatalogIndex:
    by_id: dict[str, dict[str, Any]]
    by_hcid: dict[str, dict[str, Any]]
    by_oracle: dict[str, list[dict[str, Any]]]
    by_name: dict[str, list[dict[str, Any]]]

    @classmethod
    def from_cache(cls, cache: dict[str, Any]) -> CatalogIndex:
        by_id = dict(cache.get("idMap") or {})
        by_hcid: dict[str, dict[str, Any]] = {}
        by_oracle: dict[str, list[dict[str, Any]]] = {}
        by_name: dict[str, list[dict[str, Any]]] = {}
        hcid_map = _unwrap_map(cache.get("hcidMap"))
        for hcid, card_id in hcid_map.items():
            card = by_id.get(str(card_id))
            if card:
                by_hcid[str(hcid).strip()] = card
        for card in by_id.values():
            hcid = str(card.get("hcid") or "").strip()
            if hcid and hcid not in by_hcid:
                by_hcid[hcid] = card
            oid = str(card.get("oracle_id") or "").strip()
            if oid:
                by_oracle.setdefault(oid, []).append(card)
            name = str(card.get("name") or "").strip().lower()
            if name:
                by_name.setdefault(name, []).append(card)
        return cls(by_id=by_id, by_hcid=by_hcid, by_oracle=by_oracle, by_name=by_name)

    def match_card(
        self,
        *,
        hcid: str = "",
        uuid: str = "",
        oracle_id: str = "",
        name: str = "",
        set_code: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        if uuid and uuid in self.by_id:
            return self.by_id[uuid], f"uuid:{uuid}"
        if hcid and hcid in self.by_hcid:
            return self.by_hcid[hcid], f"hcid:{hcid}"
        if oracle_id and oracle_id in self.by_oracle:
            cards = self.by_oracle[oracle_id]
            if len(cards) == 1:
                return cards[0], f"oracle:{oracle_id}"
            needle = _normalize_set(set_code)
            if needle:
                for c in cards:
                    if _normalize_set(str(c.get("set") or "")) == needle:
                        return c, f"oracle+set:{oracle_id}"
            return cards[0], f"oracle_ambiguous:{oracle_id}"
        if name:
            cards = self.by_name.get(name.strip().lower(), [])
            if len(cards) == 1:
                return cards[0], f"name:{name}"
            needle = _normalize_set(set_code)
            if needle:
                for c in cards:
                    if _normalize_set(str(c.get("set") or "")) == needle:
                        return c, f"name+set:{name}"
        return None, ""


def _header_has(headers: list[str], col_1based: int) -> bool:
    i = col_1based - 1
    if i < 0 or i >= len(headers):
        return False
    return bool(str(headers[i] or "").strip())


def _add_forward(
    changes: list[FieldChange],
    *,
    field_name: str,
    col: int,
    current: str,
    proposed: str,
    overwrite_conflicts: bool = False,
) -> None:
    """HF → sheet: fill empty cells (apply); conflicting non-empty values are log-only unless overwrite."""
    cur = (current or "").strip()
    prop = (proposed or "").strip()
    if cur == prop:
        return
    # Never blank a populated sheet cell from empty Hellfall
    if not prop and cur:
        return
    if not cur and prop:
        changes.append(
            FieldChange(
                field=field_name,
                col=col,
                current=cur,
                proposed=prop,
                apply=True,
                kind="fill",
            )
        )
        return
    # Both sides non-empty and differ
    changes.append(
        FieldChange(
            field=field_name,
            col=col,
            current=cur,
            proposed=prop,
            apply=overwrite_conflicts,
            kind="conflict" if not overwrite_conflicts else "replace",
        )
    )


def _diff_unapproved(
    row: list[str],
    card: dict[str, Any],
    *,
    overwrite_tags: bool,
    overwrite_conflicts: bool,
) -> tuple[list[FieldChange], list[ReverseOp]]:
    fwd: list[FieldChange] = []
    rev: list[ReverseOp] = []
    ow = overwrite_conflicts

    _add_forward(
        fwd,
        field_name="hcid",
        col=UA_HCID,
        current=_cell(row, UA_HCID),
        proposed=str(card.get("hcid") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="name",
        col=UA_NAME,
        current=_cell(row, UA_NAME),
        proposed=str(card.get("name") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="image",
        col=UA_IMAGE,
        current=_cell(row, UA_IMAGE),
        proposed=str(card.get("image") or ""),
        overwrite_conflicts=ow,
    )
    # Database sheets: skip creators — sheet owns that column.
    # Set codes: always allow HF→sheet replace on --apply (not gated on --overwrite-conflicts).
    _add_forward(
        fwd,
        field_name="set",
        col=UA_SET,
        current=_normalize_set(_cell(row, UA_SET)),
        proposed=_normalize_set(str(card.get("set") or "")),
        overwrite_conflicts=True,
    )
    _add_forward(
        fwd,
        field_name="id",
        col=UA_UUID,
        current=_cell(row, UA_UUID),
        proposed=str(card.get("id") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="oracle_id",
        col=UA_ORACLE,
        current=_cell(row, UA_ORACLE),
        proposed=str(card.get("oracle_id") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="accepted_order",
        col=UA_AO,
        current=_cell(row, UA_AO),
        proposed=str(card.get("accepted_order") or ""),
        overwrite_conflicts=ow,
    )
    # Rulings (col H): skipped for now — newline/whitespace drift is noisy.

    sheet_tags = _cell(row, UA_TAGS)
    merged = _merge_tags(sheet_tags, card.get("base_tags"), overwrite=overwrite_tags)
    if _parse_tags(sheet_tags) != _parse_tags(merged):
        fwd.append(
            FieldChange(
                field="base_tags",
                col=UA_TAGS,
                current=sheet_tags,
                proposed=merged,
                apply=True,
                kind="replace" if overwrite_tags else "merge",
            )
        )
    # Reverse tags vs post-forward sheet so HF-only tags (merged onto sheet) are not
    # reported as would_remove_from_hf.
    rev.extend(_reverse_tag_ops(merged, card.get("base_tags")))

    _append_postcard_reverse(
        rev,
        (
            ("name", _cell(row, UA_NAME), str(card.get("name") or "")),
            ("image", _cell(row, UA_IMAGE), str(card.get("image") or "")),
            (
                "set",
                _normalize_set(_cell(row, UA_SET)),
                _normalize_set(str(card.get("set") or "")),
            ),
        ),
    )

    return fwd, rev


def _append_postcard_reverse(
    rev: list[ReverseOp],
    pairs: Iterable[tuple[str, str, str]],
) -> None:
    """Log sheet→HF postcard ops when the sheet value differs from Hellfall."""
    for field_name, sheet_val, hf_val in pairs:
        s = sheet_val.strip()
        h = hf_val.strip()
        if s and s != h:
            rev.append(
                ReverseOp(
                    kind="postcard",
                    detail=f"{field_name}: sheet={s!r} hf={h!r}",
                )
            )


def _diff_approved(
    row: list[str],
    card: dict[str, Any],
    headers: list[str],
    *,
    overwrite_tags: bool,
    overwrite_conflicts: bool,
) -> tuple[list[FieldChange], list[ReverseOp]]:
    fwd: list[FieldChange] = []
    rev: list[ReverseOp] = []
    ow = overwrite_conflicts

    _add_forward(
        fwd,
        field_name="hcid",
        col=AP_HCID,
        current=_cell(row, AP_HCID),
        proposed=str(card.get("hcid") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="name",
        col=AP_NAME,
        current=_cell(row, AP_NAME),
        proposed=str(card.get("name") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="image",
        col=AP_IMAGE,
        current=_cell(row, AP_IMAGE),
        proposed=str(card.get("image") or ""),
        overwrite_conflicts=ow,
    )
    # Set codes: always allow HF→sheet replace on --apply (not gated on --overwrite-conflicts).
    _add_forward(
        fwd,
        field_name="set",
        col=AP_SET,
        current=_normalize_set(_cell(row, AP_SET)),
        proposed=_normalize_set(str(card.get("set") or "")),
        overwrite_conflicts=True,
    )

    # Optional columns if headers present (may not exist on approved). Skip creators.
    for field_name, col, proposed in (
        ("id", UA_UUID, str(card.get("id") or "")),
        ("oracle_id", UA_ORACLE, str(card.get("oracle_id") or "")),
    ):
        if _header_has(headers, col):
            _add_forward(
                fwd,
                field_name=field_name,
                col=col,
                current=_cell(row, col),
                proposed=proposed,
                overwrite_conflicts=ow,
            )

    if _header_has(headers, UA_TAGS):
        sheet_tags = _cell(row, UA_TAGS)
        merged = _merge_tags(sheet_tags, card.get("base_tags"), overwrite=overwrite_tags)
        if _parse_tags(sheet_tags) != _parse_tags(merged):
            fwd.append(
                FieldChange(
                    field="base_tags",
                    col=UA_TAGS,
                    current=sheet_tags,
                    proposed=merged,
                    apply=True,
                    kind="replace" if overwrite_tags else "merge",
                )
            )
        rev.extend(_reverse_tag_ops(merged, card.get("base_tags")))

    _append_postcard_reverse(
        rev,
        (
            ("name", _cell(row, AP_NAME), str(card.get("name") or "")),
            ("image", _cell(row, AP_IMAGE), str(card.get("image") or "")),
            (
                "set",
                _normalize_set(_cell(row, AP_SET)),
                _normalize_set(str(card.get("set") or "")),
            ),
        ),
    )

    return fwd, rev


def _diff_tokens(
    row: list[str],
    card: dict[str, Any],
    *,
    overwrite_conflicts: bool,
) -> tuple[list[FieldChange], list[ReverseOp]]:
    fwd: list[FieldChange] = []
    rev: list[ReverseOp] = []
    ow = overwrite_conflicts

    # Tokens: skip name (A) and creators (H) — sheet owns those.
    _add_forward(
        fwd,
        field_name="image",
        col=TK_IMAGE,
        current=_cell(row, TK_IMAGE),
        proposed=str(card.get("image") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="collector_number",
        col=TK_COLLECTOR,
        current=_cell(row, TK_COLLECTOR),
        proposed=str(card.get("collector_number") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="id",
        col=TK_UUID,
        current=_cell(row, TK_UUID),
        proposed=str(card.get("id") or ""),
        overwrite_conflicts=ow,
    )
    _add_forward(
        fwd,
        field_name="oracle_id",
        col=TK_ORACLE,
        current=_cell(row, TK_ORACLE),
        proposed=str(card.get("oracle_id") or ""),
        overwrite_conflicts=ow,
    )

    _append_postcard_reverse(
        rev,
        (("image", _cell(row, TK_IMAGE), str(card.get("image") or "")),),
    )

    return fwd, rev


def _process_tab(
    *,
    tab_key: str,
    title: str,
    ws: Worksheet,
    index: CatalogIndex,
    overwrite_tags: bool,
    overwrite_conflicts: bool,
    limit: int | None,
    max_diffs: int | None,
) -> tuple[list[RowDiff], int, int, set[str]]:
    rows: list[list[str]] = _google_call_with_retry(ws.get_all_values)
    if not rows:
        return [], 0, 0, set()
    headers = rows[0]
    diffs: list[RowDiff] = []
    matched = 0
    unmatched_sheet = 0
    matched_ids: set[str] = set()
    data_rows = 0

    for i, row in enumerate(rows[1:], start=2):
        if limit is not None and data_rows >= limit:
            break
        if max_diffs is not None and len(diffs) >= max_diffs:
            break
        # Skip fully empty rows
        if not any(str(c).strip() for c in row):
            continue
        # Skip duplicate header rows (unapproved sheets often repeat Name/Tags/UUID).
        name_cell = _cell(row, 2 if tab_key != "tokens" else 1).lower()
        if name_cell in {"name", "card name", "token name"}:
            continue
        data_rows += 1

        if tab_key == "tokens":
            card, key = index.match_card(
                uuid=_cell(row, TK_UUID),
                oracle_id=_cell(row, TK_ORACLE),
                name=_cell(row, TK_NAME),
            )
            if not card:
                unmatched_sheet += 1
                continue
            fwd, rev = _diff_tokens(row, card, overwrite_conflicts=overwrite_conflicts)
        elif tab_key == "approved":
            card, key = index.match_card(
                hcid=_cell(row, AP_HCID),
                name=_cell(row, AP_NAME),
                set_code=_cell(row, AP_SET),
            )
            if not card:
                unmatched_sheet += 1
                continue
            fwd, rev = _diff_approved(
                row,
                card,
                headers,
                overwrite_tags=overwrite_tags,
                overwrite_conflicts=overwrite_conflicts,
            )
        else:
            card, key = index.match_card(
                hcid=_cell(row, UA_HCID),
                uuid=_cell(row, UA_UUID),
                oracle_id=_cell(row, UA_ORACLE),
                name=_cell(row, UA_NAME),
                set_code=_cell(row, UA_SET),
            )
            if not card:
                unmatched_sheet += 1
                continue
            fwd, rev = _diff_unapproved(
                row,
                card,
                overwrite_tags=overwrite_tags,
                overwrite_conflicts=overwrite_conflicts,
            )

        matched += 1
        card_id = str(card.get("id") or "")
        if card_id:
            matched_ids.add(card_id)
        if not fwd and not rev:
            continue
        diffs.append(
            RowDiff(
                tab=title,
                row=i,
                match_key=key,
                card_id=card_id,
                name=str(card.get("name") or _cell(row, 2) or _cell(row, 1)),
                forward=fwd,
                reverse=rev,
            )
        )

    return diffs, matched, unmatched_sheet, matched_ids


_WHITE = "\033[37m"


def _kind_color(kind: str) -> str:
    return {
        "fill": _GREEN,
        "merge": _GREEN,
        "replace": _YELLOW,
        "conflict": _RED,
    }.get(kind, _DIM)


def _color_tag_string(raw: str, *, kept: set[str], added: set[str], removed: set[str]) -> str:
    """Color individual tags: kept=white, added=green, removed=red. Separators stay dim."""
    if not raw:
        return _c(_DIM, "''")
    sep = _tag_separator(raw)
    # Split preserving order via _parse_tags, then re-join with colored parts
    tags = _parse_tags(raw)
    if not tags:
        return _c(_DIM, "''")
    parts: list[str] = []
    for i, tag in enumerate(tags):
        key = tag.lower()
        if key in added:
            # Color leading separator + tag together as the add (e.g. ;has-masterpiece)
            chunk = f"{sep}{tag}" if i > 0 else tag
            parts.append(_c(_GREEN, chunk))
        elif key in removed:
            if i > 0:
                parts.append(_c(_DIM, sep))
            parts.append(_c(_RED, tag))
        else:
            if i > 0:
                parts.append(_c(_DIM, sep))
            parts.append(_c(_WHITE, tag))
    # Wrap in quotes without coloring the quote marks oddly
    return "'" + "".join(parts) + "'"


def _format_forward_values(c: FieldChange) -> tuple[str, str]:
    """Return (current_display, proposed_display) with partial tag coloring when useful."""
    if c.field != "base_tags":
        cur = _c(_RED, repr(c.current)) if c.current else _c(_DIM, "''")
        if not c.proposed:
            prop = _c(_DIM, "''")
        elif not c.current:
            # fill: entire proposed value is an add
            prop = _c(_GREEN, repr(c.proposed))
        elif c.kind == "conflict":
            prop = _c(_YELLOW, repr(c.proposed))
        else:
            prop = _c(_GREEN, repr(c.proposed))
        return cur, prop

    cur_tags = _parse_tags(c.current)
    prop_tags = _parse_tags(c.proposed)
    cur_set = {t.lower() for t in cur_tags}
    prop_set = {t.lower() for t in prop_tags}
    kept = cur_set & prop_set
    added = prop_set - cur_set
    removed = cur_set - prop_set

    cur = _color_tag_string(c.current, kept=kept, added=set(), removed=removed)
    prop = _color_tag_string(c.proposed, kept=kept, added=added, removed=set())
    return cur, prop


def _print_diff(d: RowDiff) -> None:
    header = (
        f"=== {d.tab} row {d.row} | {d.name} | match={d.match_key} | id={d.card_id} ==="
    )
    print(f"\n{_c(_BOLD + _CYAN, header)}")
    if d.forward:
        print(_c(_BOLD, "  HF → sheet:"))
        for c in d.forward:
            flag = "" if c.apply else _c(_YELLOW, " [log-only]")
            cell = f"{_column_letter(c.col)}{d.row}"
            kind = _c(_kind_color(c.kind), f"[{c.kind}]")
            field = _c(_BOLD, c.field)
            cur, prop = _format_forward_values(c)
            arrow = _c(_BOLD, "→")
            print(f"    {kind} {field} {_c(_BLUE, cell)}: {cur} {arrow} {prop}{flag}")
    else:
        print(_c(_DIM, "  HF → sheet: (no changes)"))
    if d.reverse:
        print(_c(_BOLD + _MAGENTA, "  Reverse (sheet → HF), log only:"))
        for op in d.reverse:
            if op.kind == "would_add_to_hf":
                kind = _c(_GREEN, op.kind)
            elif op.kind == "would_remove_from_hf":
                kind = _c(_RED, op.kind)
            else:
                kind = _c(_YELLOW, op.kind)
            print(f"    {kind}: {_c(_CYAN, op.detail)}")
    else:
        print(_c(_DIM, "  Reverse (sheet → HF): (no changes)"))


def _apply_diffs(ws_by_title: dict[str, Worksheet], diffs: Iterable[RowDiff]) -> int:
    cells_by_title: dict[str, list[Cell]] = {}
    for d in diffs:
        for c in d.forward:
            if not c.apply:
                continue
            cells_by_title.setdefault(d.tab, []).append(
                Cell(row=d.row, col=c.col, value=c.proposed)
            )
    written = 0
    for title, cells in cells_by_title.items():
        ws = ws_by_title[title]
        # gspread batch update in chunks
        chunk = 500
        for i in range(0, len(cells), chunk):
            batch = cells[i : i + chunk]
            _google_call_with_retry(lambda b=batch: ws.update_cells(b, value_input_option="RAW"))
            written += len(batch)
            print(f"[sync] wrote {len(batch)} cells to {title}")
    return written


def _parse_tabs(raw: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for part in raw.split(","):
        key = part.strip().lower()
        if not key:
            continue
        if key not in TAB_ALIASES:
            raise SystemExit(f"unknown tab {part!r}; use: {', '.join(TAB_ALIASES)}")
        out.append((key if key != "tokens-unapproved" else "tokens", TAB_ALIASES[key]))
    if not out:
        raise SystemExit("no tabs selected")
    # dedupe by title preserving order
    seen: set[str] = set()
    deduped: list[tuple[str, str]] = []
    for key, title in out:
        if title in seen:
            continue
        seen.add(title)
        deduped.append((key, title))
    return deduped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tabs",
        default="unapproved,tokens",
        help="Comma list: unapproved, tokens (default); approved still available if needed",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max sheet data rows to scan per tab (from the top; Panopticon is ~row 9108)",
    )
    parser.add_argument(
        "--max-diffs",
        type=int,
        default=None,
        help="Stop after this many rows-with-diffs per tab (scans further than --limit)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write HF→sheet changes (default is dry-run)",
    )
    parser.add_argument(
        "--overwrite-tags",
        action="store_true",
        help="Replace sheet tags from Hellfall instead of merging",
    )
    parser.add_argument(
        "--overwrite-conflicts",
        action="store_true",
        help="With --apply, also overwrite non-empty sheet cells that differ from Hellfall "
        "(default: only fill empty sheet cells + merge tags)",
    )
    parser.add_argument("--catalog-url", default=DEFAULT_CATALOG_URL)
    parser.add_argument("--sets-url", default=DEFAULT_SETS_URL)
    parser.add_argument("--jsonl", default=None, help="Write per-row diffs to this path")
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors in diff output",
    )
    args = parser.parse_args(argv)
    _enable_color(force_off=args.no_color)

    tabs = _parse_tabs(args.tabs)
    mode = "APPLY" if args.apply else "DRY-RUN"
    mode_s = _c(_GREEN if args.apply else _YELLOW, mode)
    print(
        f"[sync] mode={mode_s} tabs={[t for _, t in tabs]} "
        f"limit={args.limit} max_diffs={args.max_diffs}"
    )

    try:
        cache = load_catalog(args.catalog_url, args.sets_url)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
        print(f"[sync] catalog fetch failed: {e}", file=sys.stderr)
        return 1

    index = CatalogIndex.from_cache(cache)
    workbook = googleClient.open_by_key(hc_constants.HELLSCUBE_DATABASE)
    ws_by_title: dict[str, Worksheet] = {}

    all_diffs: list[RowDiff] = []
    total_matched = 0
    total_unmatched_sheet = 0
    all_matched_ids: set[str] = set()

    for tab_key, title in tabs:
        print(f"[sync] loading sheet {title!r}")
        ws = _google_call_with_retry(lambda t=title: workbook.worksheet(t))
        ws_by_title[title] = ws
        diffs, matched, unmatched, matched_ids = _process_tab(
            tab_key=tab_key,
            title=title,
            ws=ws,
            index=index,
            overwrite_tags=args.overwrite_tags,
            overwrite_conflicts=args.overwrite_conflicts,
            limit=args.limit,
            max_diffs=args.max_diffs,
        )
        all_diffs.extend(diffs)
        total_matched += matched
        total_unmatched_sheet += unmatched
        all_matched_ids |= matched_ids
        print(
            f"[sync] {title}: matched={matched} unmatched_sheet={unmatched} "
            f"rows_with_diff={len(diffs)}"
        )

    for d in all_diffs:
        _print_diff(d)

    applyable = sum(1 for d in all_diffs for c in d.forward if c.apply)
    log_only = sum(1 for d in all_diffs for c in d.forward if not c.apply)
    reverse_ops = sum(len(d.reverse) for d in all_diffs)
    catalog_unmatched = len(index.by_id) - len(all_matched_ids)

    print(f"\n{_c(_BOLD, '--- summary ---')}")
    print(f"matched rows:           {total_matched}")
    print(f"unmatched sheet rows:   {_c(_YELLOW, str(total_unmatched_sheet))}")
    print(f"catalog cards not hit:  {catalog_unmatched} (approx; tokens/cards share catalog)")
    print(f"HF→sheet apply cells:   {_c(_GREEN, str(applyable))}")
    print(f"HF→sheet log-only:      {_c(_YELLOW, str(log_only))}")
    print(f"reverse ops (log):      {_c(_MAGENTA, str(reverse_ops))}")

    if args.jsonl:
        with open(args.jsonl, "w", encoding="utf-8") as f:
            for d in all_diffs:
                rec = {
                    "tab": d.tab,
                    "row": d.row,
                    "match_key": d.match_key,
                    "card_id": d.card_id,
                    "name": d.name,
                    "forward": [
                        {
                            "field": c.field,
                            "col": c.col,
                            "cell": f"{_column_letter(c.col)}{d.row}",
                            "current": c.current,
                            "proposed": c.proposed,
                            "apply": c.apply,
                            "kind": c.kind,
                        }
                        for c in d.forward
                    ],
                    "reverse": [{"kind": o.kind, "detail": o.detail} for o in d.reverse],
                }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[sync] wrote {args.jsonl}")

    if args.apply:
        written = _apply_diffs(ws_by_title, all_diffs)
        print(f"[sync] applied {written} cell writes")
    else:
        print("[sync] dry-run only; pass --apply to write HF→sheet")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
