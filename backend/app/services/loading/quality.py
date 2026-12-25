"""Data-quality checks run before any optimization.

The checks never silently overwrite a source total. They report the line-item
sum, the source-stated total (when found), the difference, and which rows are
included. Missing/zero/negative dimensions and mass, duplicates, formula cells
without a cached result, ambiguous package counts, and items that exceed the
container in every allowed orientation are flagged.

A cargo *line* may declare several physical packages.  Totals here therefore
multiply each line's per-package volume / weight by ``package_count``; they do
not silently equate the number of spreadsheet rows with the number of boxes.
"""

from __future__ import annotations

import re

from dataclasses import asdict, dataclass, field

from .container_specs import ContainerProfile
from .manifest import CargoPackage, CargoRow, find_source_totals
from . import weight_semantics as wsem


@dataclass
class QualityIssue:
    code: str
    severity: str  # error | warning | info
    message: str
    cargo_ids: list[str] = field(default_factory=list)
    #: Set on ``DATA_RECONCILIATION_WARNING``: the numbers the warning is about,
    #: so a reader does not have to parse the message to get them.
    subtype: str | None = None
    detail_sum_kg: float | None = None
    declared_kg: float | None = None
    difference_kg: float | None = None
    difference_pct: float | None = None
    cells: list[str] = field(default_factory=list)
    recommendation: str | None = None
    affects_formal_payload: bool | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class QualityReport:
    line_count: int
    package_count: int
    declared_package_count: int
    total_volume_m3: float
    #: Sum of weights the source declared as gross.  None when the sheet never
    #: declared one — a net weight must not be promoted into this field.
    total_gross_weight_kg: float | None
    total_net_weight_kg: float | None
    #: The magnitude the solver actually used (gross when known, otherwise the
    #: next best declared weight).  Kept beside — never instead of — the two
    #: fields above, so "we do not know the gross" and "we have no number at
    #: all" stay distinguishable while packing still sees a real mass.
    total_planning_mass_kg: float | None
    source_weight_kg: float | None
    weight_difference_kg: float | None
    source_volume_m3: float | None
    volume_difference_m3: float | None
    missing_gross_ids: list[str] = field(default_factory=list)
    issues: list[QualityIssue] = field(default_factory=list)
    #: What kind of weight ``source_weight_kg`` holds.  A single field must not
    #: silently carry net one time and gross the next.
    source_weight_type: str | None = None
    #: Shipment-level declarations kept beside — never inside — the detail sums.
    source_declared_net_weight_kg: float | None = None
    source_declared_gross_weight_kg: float | None = None
    source_container_gross_total_kg: float | None = None
    #: Compact evidence block from ``weight_audit``: status, payload basis,
    #: differences and source totals.
    weight_evidence: dict = field(default_factory=dict)
    #: Which weight classes occur in the manifest, and how the planning mass was
    #: labelled overall (``gross`` / ``net`` / ``mixed`` / ``none``).
    #: ``SHIPMENT`` when the declaration and this plan cover the same cartons;
    #: ``SUBSET`` when the plan is one container of a split shipment, in which
    #: case no difference is computed rather than a misleading one.
    weight_difference_scope: str = "SHIPMENT"
    weight_basis_counts: dict[str, int] = field(default_factory=dict)
    planning_mass_basis: str = wsem.MISSING
    planning_mass_basis_label: str = ""
    #: True only when every weighed package rests on a source-declared gross
    #: weight, i.e. the payload verdict may be presented as formal.
    formal_payload_verified: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def package_volume_m3(p: CargoPackage) -> float | None:
    if p.length_mm and p.width_mm and p.height_mm:
        return (p.length_mm * p.width_mm * p.height_mm) / 1e9
    return None


def _line_count(p: CargoPackage) -> int:
    try:
        return max(1, int(round(p.package_count or 1)))
    except (TypeError, ValueError):
        return 1


def _find_source_totals(rows: list[CargoRow]) -> tuple[float | None, float | None]:
    """Backward-compatible helper returning (gross weight, volume)."""
    totals = find_source_totals(rows)
    weight = totals.get("gross_weight_kg")
    volume = totals.get("volume_m3")
    return (float(weight) if weight is not None else None,
            float(volume) if volume is not None else None)


def run_quality_checks(rows: list[CargoRow], packages: list[CargoPackage],
                       container: ContainerProfile,
                       weight_audit: dict | None = None,
                       packages_are_subset: bool = False) -> QualityReport:
    """Check the parsed cargo, optionally against the workbook's own totals.

    ``weight_audit`` is the footer scan from :mod:`weight_audit`.  When it is
    present its declarations win over the row-based ``find_source_totals`` and
    the precise reconciliation warnings replace the coarse "totals disagree"
    one, so the same difference is never reported twice in two different ways.

    ``packages_are_subset`` says ``packages`` is one container's share of the
    manifest while ``rows`` is still the whole workbook.  The workbook footer
    declares the **shipment**, so comparing it with a single container's total
    would manufacture a difference the size of the other containers.  Those
    three checks are then skipped and the report says so explicitly, rather than
    dropping them quietly and letting the page look like it verified something.
    """
    issues: list[QualityIssue] = []
    seen_ids: set[str] = set()

    total_volume = 0.0
    volume_complete = True
    total_gross = 0.0
    have_gross = False
    total_net = 0.0
    have_net = False
    total_planning = 0.0
    have_planning = False
    missing_gross: list[str] = []
    weight_classes: list[str] = []
    package_count = 0
    declared_package_count = 0

    for p in packages:
        count = _line_count(p)
        package_count += count
        declared_package_count += count

        if p.cargo_id in seen_ids:
            issues.append(QualityIssue("DUPLICATE_ID", "error",
                                       f"重复的货物编号 {p.cargo_id}", [p.cargo_id]))
        seen_ids.add(p.cargo_id)

        # Missing / zero / negative dimensions or mass.
        for dim_name, dim in (("长", p.length_mm), ("宽", p.width_mm), ("高", p.height_mm)):
            if dim is None:
                issues.append(QualityIssue("MISSING_DIMENSION", "error",
                                           f"{p.cargo_id} 缺少{dim_name}尺寸", [p.cargo_id]))
            elif dim <= 0:
                issues.append(QualityIssue("INVALID_DIMENSION", "error",
                                           f"{p.cargo_id} {dim_name}为零或负值", [p.cargo_id]))
            elif dim > 30000:
                issues.append(QualityIssue("IMPLAUSIBLE_DIMENSION", "warning",
                                           f"{p.cargo_id} {dim_name} {dim:g}mm 明显偏大，请确认单位",
                                           [p.cargo_id]))
        klass = wsem.classify(p)
        weight_classes.append(klass)
        mass = wsem.mass_of(p)
        if p.gross_weight_kg is None:
            missing_gross.append(p.cargo_id)
        # Judge the number that will actually be used, not the field name.  A
        # package whose only weight is net still has a real mass; calling that
        # "missing" would push the solver toward a zero-kilogram carton.
        if mass is None:
            issues.append(QualityIssue("MISSING_WEIGHT", "warning",
                                       f"{p.cargo_id} 缺少任何可用重量，无法计算该件质量",
                                       [p.cargo_id]))
        elif mass <= 0:
            issues.append(QualityIssue("INVALID_WEIGHT", "error",
                                       f"{p.cargo_id} 重量为零或负值", [p.cargo_id]))
        elif mass > 80000:
            issues.append(QualityIssue("IMPLAUSIBLE_WEIGHT", "warning",
                                       f"{p.cargo_id} 单件重量 {mass:g}kg 明显偏大，请确认单位",
                                       [p.cargo_id]))

        vol = package_volume_m3(p)
        if vol is None:
            volume_complete = False
        else:
            total_volume += vol * count

        if p.gross_weight_kg is not None and (
                klass in wsem.VERIFIED_GROSS or klass == wsem.CUSTOMER_DECLARED_GROSS):
            # 客户档案认定的毛重计入"已知毛重"合计，但不进入 formal_verified：
            # 那是这本书面的 G.W. 声明与否的问题，两者不能合并。
            total_gross += p.gross_weight_kg * count
            have_gross = True
        if p.net_weight_kg is not None:
            total_net += p.net_weight_kg * count
            have_net = True
        if mass is not None:
            total_planning += mass * count
            have_planning = True

        # Oversize: does not fit in any allowed orientation.
        if p.length_mm and p.width_mm and p.height_mm:
            dims = [p.length_mm, p.width_mm, p.height_mm]
            c = container
            # Footprint rotation swaps length/width; height stays vertical.
            orientations = ([(dims[0], dims[1]), (dims[1], dims[0])]
                            if p.can_rotate_90 else [(dims[0], dims[1])])
            fits = False
            tight = False
            for fp_l, fp_w in orientations:
                if (fp_l <= c.internal_length_mm and fp_w <= c.internal_width_mm
                        and dims[2] <= c.internal_height_mm):
                    fits = True
                    if (c.internal_width_mm - fp_w < 20 or c.internal_height_mm - dims[2] < 20):
                        tight = True
            if not fits:
                issues.append(QualityIssue(
                    "OVERSIZE", "error",
                    f"{p.cargo_id} 在所有允许朝向下均超出 {c.code} 内尺寸/箱门",
                    [p.cargo_id],
                ))
            elif tight:
                issues.append(QualityIssue("TIGHT_CLEARANCE", "warning",
                                           f"{p.cargo_id} 与箱体间隙极小（<20mm），需现场确认",
                                           [p.cargo_id]))

        # Package count / quantity distinction.
        if count > 1 and klass in (wsem.LINE_TOTAL_GROSS, wsem.LINE_TOTAL_NET):
            per = wsem.mass_of(p)
            issues.append(QualityIssue(
                "WEIGHT_LINE_TOTAL", "info",
                f"{p.cargo_id} 的重量按行合计理解，已按 {count} 件分摊为单件 {per:.3f}kg"
                if per is not None else
                f"{p.cargo_id} 的重量按行合计理解，已按 {count} 件分摊",
                [p.cargo_id],
            ))
        if p.quantity is not None and count and p.quantity != count:
            issues.append(QualityIssue(
                "QUANTITY_VS_PACKAGE_COUNT", "info",
                f"{p.cargo_id} 数量 {p.quantity:g} 与件数 {count} 不同；按 {count} 件物理包装处理",
                [p.cargo_id],
            ))

        # Stacking evidence.
        if p.stackable:
            if p.max_top_load_kg is None:
                issues.append(QualityIssue(
                    "STACK_TOP_LOAD_MISSING", "warning",
                    f"{p.cargo_id} 标记可堆码，但缺少已确认的允许顶载荷，禁止用于堆码",
                    [p.cargo_id],
                ))
            if p.max_stack_layers is None:
                issues.append(QualityIssue(
                    "STACK_LAYERS_MISSING", "warning",
                    f"{p.cargo_id} 标记可堆码，但缺少最大堆码层数，禁止用于堆码",
                    [p.cargo_id],
                ))

    # Formula cells whose cached result is missing (openpyxl data_only=True
    # returns None).  Reading them as zero would invent data, so flag instead.
    for row in rows:
        for cell in row.cells.values():
            if cell.cached_missing:
                issues.append(QualityIssue(
                    "FORMULA_CACHE_MISSING", "warning",
                    f"{row.sheet} 第 {row.row_index + 1} 行 {cell.column_letter or ''} 列公式没有缓存值；"
                    "请用 Excel/LibreOffice 重新计算并保存后再解析",
                    [],
                ))

    # One summary per weight class rather than one warning per carton: eighty
    # copies of the same sentence hide everything else in the list.
    class_counts = wsem.counts(weight_classes)
    net_like_ids = [p.cargo_id for p in packages
                    if wsem.classify(p) in (wsem.NET, wsem.LINE_TOTAL_NET)]
    if net_like_ids:
        issues.append(QualityIssue(
            "NET_ONLY_WEIGHT", "warning",
            f"{len(net_like_ids)} 件仅有净重（来源未声明毛重），包装自重未计；"
            "总重、载荷与重心为暂定，不能作为正式毛重结论",
            net_like_ids,
        ))
    unlabelled_ids = [p.cargo_id for p in packages
                      if wsem.classify(p) == wsem.UNLABELLED]
    if unlabelled_ids:
        issues.append(QualityIssue(
            "WEIGHT_BASIS_UNVERIFIED", "warning",
            f"{len(unlabelled_ids)} 件的重量未标明净重或毛重；可用于装柜排序与重心，"
            "但载荷结论保持暂定",
            unlabelled_ids,
        ))
    estimated_ids = [p.cargo_id for p in packages
                     if wsem.classify(p) == wsem.ESTIMATED]
    if estimated_ids:
        issues.append(QualityIssue(
            "ESTIMATED_WEIGHT", "warning",
            f"{len(estimated_ids)} 件使用估算重量；总重与重心为暂定",
            estimated_ids,
        ))

    # Payload check.  It is run on the planning mass — refusing to check because
    # the gross is unknown would be worse — but the wording says which number it
    # used, and an explicitly net-based total is labelled as such.
    c = container
    if have_planning and total_planning > c.max_payload_kg:
        verified = bool(weight_classes) and all(
            cls in wsem.VERIFIED_GROSS for cls in weight_classes)
        basis_note = ("" if verified else
                      "（按净重/未标明口径的规划质量计得，实际毛重只会更高）")
        issues.append(QualityIssue(
            "PAYLOAD_EXCEEDED", "error",
            f"规划质量合计 {total_planning:.1f}kg 超过 {c.code} 最大载荷 "
            f"{c.max_payload_kg:.0f}kg{basis_note}",
        ))

    totals = find_source_totals(rows)
    audit = weight_audit or {}
    audit_declared = audit.get("declared") or {}
    audit_detail = audit.get("detail") or {}
    source_weight: float | None
    source_weight_type: str | None
    if audit:
        declared_net = audit_declared.get("net_kg")
        declared_gross = audit_declared.get("gross_kg")
        if declared_net is not None:
            source_weight, source_weight_type = float(declared_net), "net"
        elif declared_gross is not None:
            source_weight, source_weight_type = float(declared_gross), "gross"
        else:
            fallback = audit_detail.get("net_kg") or audit_detail.get("line_total_kg")
            source_weight = float(fallback) if fallback is not None else None
            source_weight_type = None
    else:
        raw_weight = totals.get("gross_weight_kg")
        source_weight = float(raw_weight) if raw_weight is not None else None
        source_weight_type = "gross" if source_weight is not None else None
    source_volume = totals.get("volume_m3")
    source_volume = float(source_volume) if source_volume is not None else None
    source_count = totals.get("package_count")
    source_count = int(source_count) if source_count is not None else None

    if packages_are_subset:
        # Columns kept, values withdrawn: the row scan still ran (a missing
        # formula cache is a fact about the file, not about this container), but
        # every quantity here describes the shipment and is not this container's
        # to compare against.
        source_weight = None
        source_weight_type = None
        source_volume = None
        source_count = None
        issues.append(QualityIssue(
            "SHIPMENT_TOTALS_NOT_COMPARED", "info",
            f"本柜装载 {len(packages)} 行，为整票的一部分；源表合计属整票口径，"
            "不与单柜比对（整票核对见方案级质量与导入步骤）",
        ))

    # A container inside a multi-container plan holds only part of the manifest.
    # Comparing that subset against a whole-shipment declaration would produce a
    # large fake "difference" (a 12.6 t container against a 47.6 t shipment), so
    # the comparison is only made when the plan actually covers the audited set.
    weight_scope = "SHIPMENT"
    audit_detail_net = audit_detail.get("net_kg")
    if audit and audit_detail_net is not None and have_net:
        declared_detail = float(audit_detail_net)
        if abs(total_net - declared_detail) > max(0.5, abs(declared_detail) * 0.001):
            weight_scope = "SUBSET"

    weight_diff = None
    if source_weight is not None and have_planning and weight_scope == "SHIPMENT":
        weight_diff = round(total_planning - source_weight, 3)
        tolerance = max(0.5, abs(source_weight) * 0.0005)
        # With a footer audit in hand the reconciliation warnings below describe
        # the difference precisely; the coarse check would only duplicate it.
        if abs(weight_diff) > tolerance and not audit:
            formula = totals.get("gross_weight_formula")
            cell = totals.get("gross_weight_cell")
            formula_note = ""
            source_rows = [
                int(ref.get("row_index", 0)) + 1
                for p in packages for ref in (p.source_refs or [])
                if isinstance(ref.get("row_index"), int)
            ]
            max_source_row = max(source_rows, default=0)
            range_omits_rows = False
            if formula:
                formula_note = f"；来源公式 {cell or ''} {formula}"
                match = re.search(r"SUM\(\s*[A-Z]+(\d+)\s*:\s*[A-Z]+(\d+)\s*\)",
                                  str(formula), re.IGNORECASE)
                if match and max_source_row:
                    end_row = int(match.group(2))
                    if end_row < max_source_row:
                        range_omits_rows = True
                        formula_note += (
                            f"；公式只加到第 {end_row} 行，"
                            f"第 {end_row + 1}–{max_source_row} 行未纳入"
                        )
            if range_omits_rows:
                issues.append(QualityIssue(
                    "SOURCE_TOTAL_FORMULA_OMITS_ROWS", "warning",
                    f"以明细重算 {total_planning:.3f}kg 作为装柜规划质量；"
                    f"源表合计 {source_weight:.3f}kg 的公式未覆盖全部明细"
                    f"（差额 {weight_diff:+.3f}kg）{formula_note}。"
                    "来源合计仅作参考，不改变本次装柜重量。",
                ))
            else:
                issues.append(QualityIssue(
                    "WEIGHT_TOTAL_MISMATCH", "warning",
                    f"明细重量合计 {total_planning:.1f}kg 与来源合计 {source_weight:.1f}kg 不一致，"
                    f"差额 {weight_diff:+.1f}kg；两者均保留{formula_note}",
                ))

    volume_diff = None
    if source_volume is not None and volume_complete:
        volume_diff = round(total_volume - source_volume, 4)
        if abs(volume_diff) > max(0.01, abs(source_volume) * 0.01):
            issues.append(QualityIssue(
                "VOLUME_TOTAL_MISMATCH", "warning",
                f"明细体积合计 {total_volume:.4f}m³ 与来源合计 {source_volume:.4f}m³ 不一致，"
                f"差额 {volume_diff:+.4f}m³",
            ))

    if source_count is not None and source_count != declared_package_count:
        issues.append(QualityIssue(
            "PACKAGE_COUNT_MISMATCH", "warning",
            f"明细件数合计 {declared_package_count} 与来源合计 {source_count} 不一致",
        ))

    if audit and not packages_are_subset:
        for warning in audit.get("warnings") or []:
            issues.append(QualityIssue(
                code="DATA_RECONCILIATION_WARNING",
                severity=str(warning.get("severity") or "warning"),
                message=warning.get("message") or "",
                subtype=warning.get("subtype"),
                detail_sum_kg=warning.get("detail_sum_kg"),
                declared_kg=warning.get("declared_kg"),
                difference_kg=warning.get("difference_kg"),
                difference_pct=warning.get("difference_pct"),
                cells=list(warning.get("cells") or []),
                recommendation=warning.get("recommendation"),
                affects_formal_payload=warning.get("affects_formal_payload"),
            ))

    if not packages:
        issues.append(QualityIssue("NO_PACKAGES", "error", "未从工作簿中识别到任何货物包装"))

    weight_evidence = {}
    if audit and not packages_are_subset:
        weight_evidence = {
            "status": audit.get("status"),
            "payload_basis": audit.get("payload_basis"),
            "formal_payload_allowed": audit.get("formal_payload_allowed"),
            "container_attribution": audit.get("container_attribution"),
            "detail_line_total_kg": audit_detail.get("line_total_kg"),
            "detail_net_kg": audit_detail.get("net_kg"),
            "detail_net_source": audit_detail.get("net_source"),
            "declared_net_kg": audit_declared.get("net_kg"),
            "declared_net_cell": audit_declared.get("net_cell"),
            "declared_gross_kg": audit_declared.get("gross_kg"),
            "declared_gross_cell": audit_declared.get("gross_cell"),
            "container_net_total_kg": audit_declared.get("container_net_total_kg"),
            "container_gross_total_kg": audit_declared.get("container_gross_total_kg"),
            "differences": audit.get("differences") or {},
            "source_weight_totals": audit.get("source_weight_totals") or [],
            "container_subtotals": audit.get("container_subtotals") or [],
        }

    planning_basis = wsem.aggregate(weight_classes)
    formal_verified = bool(weight_classes) and all(
        cls in wsem.VERIFIED_GROSS for cls in weight_classes)

    return QualityReport(
        line_count=len(packages),
        package_count=package_count,
        declared_package_count=declared_package_count,
        total_volume_m3=round(total_volume, 4),
        total_gross_weight_kg=round(total_gross, 3) if have_gross else None,
        total_net_weight_kg=round(total_net, 3) if have_net else None,
        total_planning_mass_kg=round(total_planning, 3) if have_planning else None,
        source_weight_kg=source_weight,
        weight_difference_kg=weight_diff,
        weight_difference_scope=weight_scope,
        source_volume_m3=source_volume,
        volume_difference_m3=volume_diff,
        missing_gross_ids=missing_gross,
        issues=issues,
        source_weight_type=source_weight_type,
        source_declared_net_weight_kg=audit_declared.get("net_kg"),
        source_declared_gross_weight_kg=audit_declared.get("gross_kg"),
        source_container_gross_total_kg=audit_declared.get("container_gross_total_kg"),
        weight_evidence=weight_evidence,
        weight_basis_counts=class_counts,
        planning_mass_basis=planning_basis,
        planning_mass_basis_label=wsem.aggregate_label(planning_basis),
        formal_payload_verified=formal_verified,
    )
