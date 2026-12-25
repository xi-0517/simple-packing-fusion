"""Customer parse templates: what a layout *is*, and whether this file is it.

A saved mapping is not a list of column letters.  Columns move: a customer adds
a remark column in February, exports from a different ERP in March, and the net
weight that was column I is suddenly column J.  A template keyed on letters
would then silently read the wrong column -- which is worse than not matching at
all, because it produces numbers that look right.

So a template stores what the sheet *looks like*:

* the sheet name, the header row, the column count;
* for every mapped field: its column, the **normalised header text** above it,
  and the unit token that was read from the header or the unit row;
* the whole normalised header row, in order.

Matching then scores a new workbook against that structure.  Header text
outranks position: a field whose header reads the same is a match wherever it
sits, while a field that merely still sits in the same column scores half.  A
layout that has drifted by one inserted column keeps most of its score; a
different customer's workbook scores near zero and is left alone.

Nothing here writes to the database.  It decides, and the caller records the
decision -- including the score -- so a later reader can see why a template was
applied instead of having to trust that it was.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

#: Fields that decide whether a layout is the same one, and how much each
#: matters.  A size column and a package count are what make a parse usable; a
#: remark column is not worth matching on.
FIELD_WEIGHTS: dict[str, int] = {
    "package_count": 3,
    "dimensions": 3,
    "volume_per_package": 2,
    "item_quantity": 2,
    "line_net_weight": 2,
    "piece_net_weight": 2,
    "group_gross_weight": 2,
    "cargo_name": 1,
    "cargo_code": 1,
    "group_no": 1,
    "drawing_no": 1,
}

#: Below this the layout is treated as a different one.  Chosen so that losing a
#: single high-weight field (a moved size column) still matches -- the operator
#: is shown the score and can reject it -- while sharing only a cargo name and a
#: quantity does not.
MATCH_THRESHOLD = 0.72

_PUNCT = re.compile(r"[\s\u3000()（）\[\]【】:：,，.。/／\\_\-—+*#]+")
_UNIT_NOISE = re.compile(r"(kg|kgs|千克|公斤|mm|cm|m3|m³|cbm|pcs|pc|pkg|ctns?|件|箱|台|只|个)", re.I)


def normalise_header(value: Any) -> str:
    """Header text reduced to what survives cosmetic differences.

    Lower-cased, punctuation and whitespace removed, and unit words dropped:
    ``毛重 kg`` / ``毛重(KG)`` / ``毛重／公斤`` are the same column, and a
    template saved from one export has to recognise the others.  The unit is
    kept separately as evidence -- dropping it here does not lose it.
    """
    text = str(value or "").strip().lower()
    if not text:
        return ""
    text = _PUNCT.sub("", text)
    text = _UNIT_NOISE.sub("", text)
    return text


def structure_features(preview: dict) -> dict:
    """The structure of a parsed workbook, as a template should remember it."""
    mapping = preview.get("mapping") or {}
    headers: list[dict] = []
    for column in preview.get("columns") or []:
        headers.append({
            "column": column.get("column"),
            "text": normalise_header(column.get("header")),
            "unit": (column.get("normalized_unit") or None),
        })
    fields: dict[str, dict] = {}
    for field, entry in mapping.items():
        if not isinstance(entry, dict) or entry.get("canonical_field"):
            # Legacy aliases are readable views of a canonical field, not
            # separate facts about the sheet.
            continue
        if not entry.get("column"):
            continue
        header_text = normalise_header(
            entry.get("header") or _header_of(headers, entry.get("column")))
        fields[field] = {
            "column": entry.get("column"),
            "header": header_text,
            # The header and its unit together: ``净重 kg`` and ``净重 kg/台``
            # normalise to the same text, and they mean different things.  The
            # unit is what keeps a per-piece column from matching a line total.
            "header_key": header_key(header_text, entry.get("normalized_unit")),
            "header_raw": entry.get("header"),
            "unit": entry.get("normalized_unit"),
            "method": entry.get("mapping_method"),
        }
    # The preview already computes a layout hash over the sheet, the header row
    # and every column's header text.  Reuse it rather than inventing a second
    # definition: a template saved before structures existed carries that same
    # hash, and the exact-layout branch has to be able to recognise it.
    signature = preview.get("structure_hash") or hashlib.sha256("|".join(
        f"{item['column']}:{item['text']}" for item in headers
    ).encode("utf-8")).hexdigest()
    return {
        "sheet": preview.get("selected_sheet"),
        "header_row": preview.get("header_row"),
        "column_count": len(headers),
        "headers": headers,
        "fields": fields,
        "signature": signature,
    }


def header_key(text: str | None, unit: str | None) -> str:
    """A header's identity: its words and its unit, not its position."""
    return f"{text or ''}|{(unit or '').lower()}"


def _header_of(headers: list[dict], column: Any) -> str | None:
    for item in headers:
        if item["column"] == column:
            return item["text"]
    return None


def similarity(stored: dict, current: dict) -> dict:
    """How much of the stored layout this workbook still is.

    Two independent signals, deliberately unequal:

    ``field_score``  weighted agreement on the fields the template actually
                     maps, counted per field as full credit for the same header
                     text and half credit for the same column position;
    ``header_score`` the overlap between the two whole header rows, which
                     catches a renamed sheet or a different report entirely.

    A file whose columns all shifted right by one keeps a high field score (the
    header text moved with the data) and a header score of 1, so it still
    matches.  A different customer's invoice scores low on both.
    """
    stored_fields = (stored or {}).get("fields") or {}
    current_fields = (current or {}).get("fields") or {}
    exact = bool((stored or {}).get("signature")) \
        and (stored or {}).get("signature") == (current or {}).get("signature")
    if exact:
        # The whole header row, its order and the sheet are identical.  This is
        # not matching on column letters: the signature is a hash of the entire
        # normalised header row, so a layout that gained, lost or renamed a
        # column produces a different one.  It keeps templates saved before
        # structures existed usable, and it is the strongest statement the
        # system can make about two workbooks being the same report.
        matched = {field: {"by": "signature", "stored": entry.get("column"),
                           "current": (current_fields.get(field) or {}).get("column")}
                   for field, entry in stored_fields.items()}
        return {
            "score": 1.0, "field_score": 1.0, "header_score": 1.0,
            "matched_fields": matched, "matched_count": len(matched),
            "considered_fields": sum(FIELD_WEIGHTS.get(field, 1) for field in stored_fields),
            "same_sheet": (stored or {}).get("sheet") == (current or {}).get("sheet"),
            "same_signature": True,
        }
    matched: dict[str, dict] = {}
    earned = 0.0
    possible = 0
    for field, weight in FIELD_WEIGHTS.items():
        reference = stored_fields.get(field)
        if not reference:
            continue
        possible += weight
        found = current_fields.get(field)
        if not found:
            continue
        same_header = (reference.get("header_key") and found.get("header_key")
                       and reference["header_key"] == found["header_key"])
        same_column = reference.get("column") == found.get("column")
        if same_header:
            earned += weight if same_column else weight * 0.9
            matched[field] = {
                "by": "header+column" if same_column else "header",
                "stored": reference.get("column"), "current": found.get("column"),
            }
        elif same_column:
            earned += weight * 0.5
            matched[field] = {"by": "column", "stored": reference.get("column"),
                              "current": found.get("column")}
    field_score = earned / possible if possible else 0.0

    stored_headers = {item["text"] for item in (stored or {}).get("headers") or []
                      if item.get("text")}
    current_headers = {item["text"] for item in (current or {}).get("headers") or []
                       if item.get("text")}
    if stored_headers and current_headers:
        header_score = len(stored_headers & current_headers) / len(stored_headers | current_headers)
    else:
        header_score = 0.0

    score = round(0.75 * field_score + 0.25 * header_score, 4)
    return {
        "score": score,
        "field_score": round(field_score, 4),
        "header_score": round(header_score, 4),
        "matched_fields": matched,
        "matched_count": len(matched),
        "considered_fields": possible,
        "same_sheet": (stored or {}).get("sheet") == (current or {}).get("sheet"),
        "same_signature": (stored or {}).get("signature") == (current or {}).get("signature"),
    }


def best_match(current: dict, candidates: list[dict]) -> dict | None:
    """The highest-scoring template above the threshold, with its evidence.

    ``candidates`` are ``{"template": row, "structure": features}`` pairs.  Ties
    break towards the newer version, because the newer one is the mapping the
    customer most recently agreed to.
    """
    best: dict | None = None
    for candidate in candidates:
        detail = similarity(candidate.get("structure") or {}, current)
        if detail["score"] < MATCH_THRESHOLD:
            continue
        entry = {**detail, **candidate, "detail": detail}
        if best is None:
            best = entry
            continue
        if entry["score"] > best["score"]:
            best = entry
        elif entry["score"] == best["score"]:
            if (entry.get("version") or 0) > (best.get("version") or 0):
                best = entry
    return best


def mapping_from_structure(structure: dict) -> dict:
    """The column map a template should re-apply: field -> column."""
    return {field: entry["column"]
            for field, entry in (structure.get("fields") or {}).items()
            if entry.get("column")}


def resolve_mapping(stored_structure: dict, current_structure: dict,
                    detail: dict | None = None) -> tuple[dict, dict]:
    """Re-point a template's fields at *this* sheet's columns.

    The stored mapping is a record of where the fields were, not an instruction
    about where they are.  Applying it verbatim to a sheet that gained a column
    would read the package count as a net weight -- numbers that look plausible
    and are wrong, which is the failure mode this whole module exists to avoid.

    So each field is re-located by its header, in this order:

    1. the column whose header matches (text *and* unit) -- the field moved;
    2. the stored column, but only when that column still carries the same
       header -- the field did not move and something else did;
    3. nothing.  A field that cannot be found here is left unmapped, so the
       parse reports it as missing instead of filling it from the wrong column.
    """
    stored_fields = (stored_structure or {}).get("fields") or {}
    current_fields = (current_structure or {}).get("fields") or {}
    header_by_column = {item.get("column"): item
                        for item in (current_structure or {}).get("headers") or []}
    resolved: dict[str, Any] = {}
    notes: dict[str, dict] = {}
    if detail and detail.get("same_signature"):
        # Same layout, byte for byte on the header row: the stored columns are
        # the columns.  This is the only case where re-applying a mapping
        # verbatim is safe, and it is what keeps templates saved before
        # structures existed working.
        for field, reference in stored_fields.items():
            column = reference.get("column")
            if not column:
                continue
            unit = reference.get("unit")
            resolved[field] = {"column": column, "unit": unit} if unit else column
            notes[field] = {"column": column, "because": "signature", **({"unit": unit} if unit else {})}
        return resolved, notes
    for field, reference in stored_fields.items():
        wanted = reference.get("header_key")
        found = current_fields.get(field)
        column: str | None = None
        because = ""
        if found and wanted and found.get("header_key") == wanted:
            column = found["column"]
            because = ("header" if column != reference.get("column") else "header+column")
        else:
            # Second chance: scan the whole header row, not only the fields the
            # current parse happened to map.  A column the parser left
            # unassigned may still be exactly the one the template wants.
            column = next((key for key, item in header_by_column.items()
                           if wanted and header_key(item.get("text"), item.get("unit")) == wanted),
                          None)
            if column:
                because = "header_scan"
            else:
                # Third: the same words with no unit at all.  An export that
                # drops "kg/台" from its headers is still the same report, and
                # the template's remembered unit supplies what the file no
                # longer says.  Only accepted when exactly one column carries
                # that text -- two columns called 净重 are not a match, they are
                # a question.
                same_text = [key for key, item in header_by_column.items()
                             if item.get("text") and item.get("text") == reference.get("header")]
                if len(same_text) == 1:
                    column = same_text[0]
                    because = "header_text_only"
            if not column:
                stored_column = reference.get("column")
                here = header_by_column.get(stored_column)
                if (stored_column and here
                        and header_key(here.get("text"), here.get("unit")) == wanted):
                    column = stored_column
                    because = "column+header"
        if not column:
            notes[field] = {"column": None, "because": "not_found"}
            continue
        unit = reference.get("unit")
        if unit:
            # The template also remembers how the column was written.  A file
            # exported without a unit row still reads as kg/pc, because that is
            # what the customer's report means -- and the unit override path is
            # the same one the workbench uses.
            resolved[field] = {"column": column, "unit": unit}
            notes[field] = {"column": column, "because": because, "unit": unit}
        else:
            resolved[field] = column
            notes[field] = {"column": column, "because": because}
    return resolved, notes
