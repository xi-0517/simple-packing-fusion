"""V3 Release Readiness application service for confirmed parse sessions.

This module is deliberately additive.  It connects the Stage C contract gate to
the *unchanged* production solver and produces a snapshot for the unchanged
V351 lifecycle; it never writes a Plan and never claims to be the Validator.

Two decisions matter here:

1. The contract gate reads the real parse-session packages, but the solver still
   receives those original dicts unchanged.  ``PackingRequest.from_confirmed_cargo``
   round-trips through ``PhysicalPackage.to_legacy_dict()``, which drops
   production-only fields such as ``remarks``, ``color_group`` and
   ``min_exact_stack_layers``; feeding that back to the solver changes real
   customer behaviour.  The gate therefore verifies semantics while the source
   rows stay authoritative.

2. A solver result is always wrapped as a non-authoritative candidate.  The
   authoritative Plan is created only by ``v351_plan_lifecycle.create_auto`` in
   the API composition root, and validated only by ``plan_authority.validate_snapshot``.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from app.v3_contracts import (
    CargoImportIR,
    ConfirmedCargo,
    PackingCandidate,
    PackingRequest,
    PhysicalPackage,
    sha256_canonical,
)


#: Production ``SimplePackage`` weight classes that really declare a gross of
#: one carton.  ``line_total_gross`` has already been divided by the parser
#: before it reaches the SimplePackage row, so the VALUE is a per-package gross.
#: ``customer_rule_gross`` is deliberately absent: it is a customer-profile
#: reading, not a written G.W. declaration, and may not pass this gate.
_SIMPLE_VERIFIED_GROSS_BASIS = {
    "gross": "per_package",
    "line_total_gross": "per_package",
}
_SIMPLE_NET_BASIS = {"net", "line_total_net"}


def normalize_session_package(row: Mapping[str, Any]) -> dict[str, Any]:
    """Adapt a stored ``SimplePackage`` row into the legacy cargo view.

    The V351 parse anchor stores ``SimplePackage.to_dict()`` rows.  They carry
    one physical carton per row, but use different key names from the raw
    ``CargoPackage`` dict the Stage C adapter was first written against.  This
    normaliser only renames existing facts; it never upgrades an unverified
    weight to a gross.
    """
    data = dict(row)
    if "gross_weight_kg" in data or "gross_weight_basis" in data:
        return data
    if "package_id" not in data and "weight_kg" not in data:
        return data

    semantics = str(data.get("weight_semantics") or "").strip().lower()
    basis = _SIMPLE_VERIFIED_GROSS_BASIS.get(semantics)
    gross = data.get("weight_kg") if basis else None
    net = data.get("weight_kg") if semantics in _SIMPLE_NET_BASIS else None
    normalized = {
        **data,
        "cargo_id": str(data.get("package_id") or "?"),
        # One SimplePackage row IS one physical carton; this is the row
        # contract, not a guess about the workbook's group quantity.
        "package_count": 1,
        "quantity": data.get("pieces", data.get("quantity")),
        "length_mm": data.get("length_mm"),
        "width_mm": data.get("width_mm"),
        "height_mm": data.get("height_mm"),
        "gross_weight_kg": gross,
        "net_weight_kg": net,
        "gross_weight_basis": basis or "unknown",
        # Keep the original basis beside the normalized view so the confirmation
        # evidence can show what the parser actually said.
        "_v3_source_weight_semantics": semantics or None,
    }
    return normalized


def normalization_provenance(
    packages: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """What the parser said about each row's weight, before V3 normalization."""
    rows = [normalize_session_package(row) for row in packages]
    semantics = [row.get("_v3_source_weight_semantics") for row in rows]
    if not any(value is not None for value in semantics):
        return {}
    return {"simple_package_weight_semantics": semantics}


@dataclass(frozen=True)
class ConfirmedSessionSolution:
    """Everything the composition root needs, with authority kept explicit."""

    confirmed: ConfirmedCargo
    request: PackingRequest
    request_hash: str
    solver_result: dict[str, Any]
    candidate: PackingCandidate
    solver_packages: tuple[dict[str, Any], ...]
    normalization_evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def solver_stopped(self) -> bool:
        return bool(self.solver_result.get("stopped"))

    @property
    def stop_reason(self) -> str | None:
        value = self.solver_result.get("reason")
        return None if value is None else str(value)


def confirm_parse_packages(
    packages: Sequence[Mapping[str, Any]],
    *,
    import_id: str,
    source_file: str | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> ConfirmedCargo:
    """Run the Stage C confirmation gate over real parser/adapter rows.

    ``index`` is passed so each physical package gets a stable identity even
    when several cartons come from one source row.
    """
    if not isinstance(packages, Sequence) or isinstance(packages, (str, bytes)):
        raise TypeError("packages must be a sequence of mappings")
    if any(not isinstance(row, Mapping) for row in packages):
        raise TypeError("every package row must be a mapping")
    normalized = tuple(normalize_session_package(row) for row in packages)
    typed = tuple(
        PhysicalPackage.from_legacy_cargo_dict(row, index=index)
        for index, row in enumerate(normalized)
    )
    provenance_data = dict(provenance or {})
    source_semantics = [row.get("_v3_source_weight_semantics") for row in normalized]
    if any(value is not None for value in source_semantics):
        provenance_data["simple_package_weight_semantics"] = source_semantics
    ir = CargoImportIR(
        import_id=import_id,
        packages=typed,
        source_file=source_file,
        provenance=provenance_data,
    )
    return ir.to_confirmed_cargo()


def packing_request_for_confirmed_source(
    confirmed: ConfirmedCargo,
    source_packages: Sequence[Mapping[str, Any]],
    *,
    profile_id: str = "generic",
    container_codes: Sequence[str] | None = None,
    detected_company: str | None = None,
    profile_confirmed: bool = False,
    options: Mapping[str, Any] | None = None,
    db_profiles: Sequence[Mapping[str, Any]] | None = None,
    rows: Sequence[Mapping[str, Any]] | None = None,
    slots: Sequence[Mapping[str, Any]] | None = None,
) -> PackingRequest:
    """Build a solver request from gated cargo WITHOUT rewriting source rows."""
    if len(confirmed.packages) != len(source_packages):
        raise ValueError("confirmed cargo and source package count differ")
    if any(not isinstance(row, Mapping) for row in source_packages):
        raise TypeError("every source package row must be a mapping")
    return PackingRequest(
        packages=tuple(deepcopy(dict(row)) for row in source_packages),
        profile_id=profile_id,
        container_codes=(tuple(container_codes) if container_codes is not None else None),
        detected_company=detected_company,
        profile_confirmed=profile_confirmed,
        options=dict(options or {}),
        db_profiles=(
            tuple(deepcopy(dict(row)) for row in db_profiles)
            if db_profiles is not None else None
        ),
        rows=(
            tuple(deepcopy(dict(row)) for row in rows)
            if rows is not None else None
        ),
        slots=(
            tuple(deepcopy(dict(row)) for row in slots)
            if slots is not None else None
        ),
    )


def solve_confirmed_cargo(
    confirmed: ConfirmedCargo,
    request: PackingRequest,
    solve_fn,
    *,
    normalization_evidence: Mapping[str, Any] | None = None,
) -> ConfirmedSessionSolution:
    """Call the one production solver and wrap its output as a non-authoritative candidate."""
    kwargs = request.to_solver_kwargs()
    result = solve_fn(**kwargs)
    if not isinstance(result, dict):
        raise TypeError("solve_full_load must return a dict")
    candidate = PackingCandidate.from_solver_result(
        result, source_request_hash=request.request_hash())
    return ConfirmedSessionSolution(
        confirmed=confirmed,
        request=request,
        request_hash=request.request_hash(),
        solver_result=result,
        candidate=candidate,
        solver_packages=tuple(dict(row) for row in kwargs["packages"]),
        normalization_evidence=dict(normalization_evidence or {}),
    )


def _bin_code(
    slot: int,
    slots: Sequence[Mapping[str, Any]],
    codes: Sequence[str],
) -> str:
    if 0 <= slot < len(slots):
        row = slots[slot]
        code = row.get("code") or row.get("container_code")
        if code:
            return str(code)
    if 0 <= slot < len(codes):
        return str(codes[slot])
    return "20GP"


def build_v351_snapshot(
    solution: ConfirmedSessionSolution,
    *,
    parse_session_id: str,
    profile_id: str,
    source_file: str | None = None,
) -> dict[str, Any]:
    """Project a solver candidate into a V351 snapshot input.

    Only fields already computed by the solver are carried over.  No coordinate,
    count or unplaced id is invented here.  The server's existing
    ``v351_create_plan`` remains responsible for cargo master embedding, anchor
    verification, quality gate and authoritative rule-snapshot resolution.
    """
    result = solution.solver_result
    detailed = result.get("result") if isinstance(result.get("result"), Mapping) else {}
    codes = [
        str(code) for code in (
            (result.get("request") or {}).get("container_codes") or [])
    ]
    slots = [
        dict(row) for row in (
            (result.get("request") or {}).get("container_slots") or [])
        if isinstance(row, Mapping)
    ]
    space_bins = [
        row for row in (((result.get("space") or {}).get("per_bin") or []))
        if isinstance(row, Mapping)
    ]

    per_bin: list[dict[str, Any]] = []
    for index, raw_bin in enumerate(detailed.get("per_bin") or []):
        if not isinstance(raw_bin, Mapping):
            continue
        slot = int(raw_bin.get("slot", index))
        row = dict(raw_bin)
        row["slot"] = slot
        row["code"] = _bin_code(slot, slots, codes)
        row["coords"] = list(row.get("coords") or [])
        row["unplaced"] = [str(item) for item in (row.get("unplaced") or [])]
        matched_space = next(
            (space for space in space_bins if int(space.get("slot", -1)) == slot),
            {},
        )
        row["space"] = dict(matched_space)
        per_bin.append(row)

    snapshot: dict[str, Any] = {
        "plan_id": result.get("result_id"),
        "algorithm": "SIMPLE_PACKING_FULL_LOAD + V3_CONFIRMED_SESSION_APPLICATION",
        "customer_name": (result.get("request") or {}).get("detected_company"),
        "cargo_count": result.get("cargo_count"),
        "per_bin": per_bin,
        "container_slots": slots,
        "cargo_packages": [dict(row) for row in solution.solver_packages],
        "rule_snapshot": {"profile_id": profile_id},
        "v3_confirmation": {
            "parse_session_id": parse_session_id,
            "source_file": source_file,
            "confirmation_id": solution.confirmed.confirmation_id,
            "source_import_hash": solution.confirmed.source_import_hash,
            "gate_version": solution.confirmed.gate_version,
            "confirmed_package_count": len(solution.confirmed.packages),
            "request_hash": solution.request_hash,
            "solver_result_id": solution.candidate.candidate_id,
            "candidate_content_hash": solution.candidate.content_hash(),
            "candidate_is_authoritative_plan": False,
            "candidate_authority": solution.candidate.authority_reference,
            "source_rows_passed_to_solver_unchanged": True,
            "weight_semantics_from_parse_session": (
                solution.normalization_evidence.get("simple_package_weight_semantics")
            ),
            "authority": "V351",
        },
        "solution_digest": sha256_canonical({
            "solver_result": result,
            "request_hash": solution.request_hash,
        }),
    }
    return snapshot
