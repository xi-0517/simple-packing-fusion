"""CR-01 Rule Center V2 reporting helpers (catalog summary, honesty ledger)."""
from __future__ import annotations

from typing import Any

from app.services.rule_v2 import catalog


def build_center_report(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate counts per domain / severity / status and implementation honesty."""
    by_domain: dict[str, dict[str, Any]] = {}
    for domain in catalog.RULE_DOMAINS:
        by_domain[domain] = {
            "label": catalog.DOMAIN_LABELS.get(domain, domain),
            "total": 0, "approved": 0, "hard": 0,
            "implemented": 0, "partial": 0, "catalog_only": 0,
        }
    by_severity = {s: 0 for s in catalog.SEVERITIES}
    by_status = {s: 0 for s in catalog.STATUSES}
    impl = {s: 0 for s in catalog.IMPLEMENTATION_STATUSES}
    for rule in rules:
        domain = str(rule.get("rule_domain") or "")
        bucket = by_domain.setdefault(domain, {
            "label": domain, "total": 0, "approved": 0, "hard": 0,
            "implemented": 0, "partial": 0, "catalog_only": 0,
        })
        bucket["total"] += 1
        if rule.get("status") == "APPROVED":
            bucket["approved"] += 1
        if rule.get("severity") == "HARD":
            bucket["hard"] += 1
        status = str(rule.get("implementation_status") or "CATALOG_ONLY")
        key = status.lower()
        if key in bucket:
            bucket[key] += 1
        impl[status] = impl.get(status, 0) + 1
        sev = str(rule.get("severity") or "")
        by_severity[sev] = by_severity.get(sev, 0) + 1
        st = str(rule.get("status") or "")
        by_status[st] = by_status.get(st, 0) + 1
    return {
        "total_rules": len(rules),
        "by_domain": by_domain,
        "by_severity": by_severity,
        "by_status": by_status,
        "implementation": impl,
        "catalog_only_rules": [
            r.get("rule_id") for r in rules
            if r.get("implementation_status") == "CATALOG_ONLY"
        ],
    }
