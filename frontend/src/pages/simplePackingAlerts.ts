/**
 * V4 Phase A2 — parse warning / blocking presentation model (pure functions).
 *
 * The parse API returns `warnings`, `blocking_reasons`, `parse_status` and a
 * `quality_gate`.  Before V4 the basic mode rendered only two hard-coded weight
 * summaries; an operator could not see the sheet, row, field or code behind a
 * problem, and NEEDS_REVIEW items never had to be acknowledged.  This module
 * turns the raw parse result into one flat, ordered, testable alert list with
 * an explicit severity and a stable key.
 *
 * It never modifies the parse result and never decides that a BLOCKING problem
 * is acceptable: acknowledgement is a UI gate for NEEDS_REVIEW only, and the
 * server remains the authority on whether a plan may be created.
 */
import type { SimpleParseResult } from '../api/simplePacking'

export type AlertSeverity = 'INFO' | 'WARNING' | 'NEEDS_REVIEW' | 'BLOCKING'

export type ParseAlert = {
  key: string
  severity: AlertSeverity
  code: string
  message: string
  /** 涉及货物（若有）。 */
  packageId?: string
  /** 涉及字段代码（若有）。 */
  codes?: string[]
}

const SEVERITY_RANK: Record<AlertSeverity, number> = {
  BLOCKING: 0, NEEDS_REVIEW: 1, WARNING: 2, INFO: 3,
}

function safeList(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value)
    ? value.filter((x): x is Record<string, unknown> => Boolean(x) && typeof x === 'object')
    : []
}

/**
 * Flatten all parse findings into a single ordered alert list.
 * Storage keys are stable so an acknowledged NEEDS_REVIEW item stays acknowledged
 * across re-renders (a changing key would silently reset the confirmation).
 */
export function collectParseAlerts(parsed: SimpleParseResult | null): ParseAlert[] {
  if (!parsed) return []
  const alerts: ParseAlert[] = []

  // Quality gate is the strongest, most structured source: use it as the spine.
  const gate = parsed.quality_gate
  if (gate) {
    if (gate.verdict === 'BLOCKED' && gate.blocking_count > 0) {
      alerts.push({
        key: 'gate:blocked', severity: 'BLOCKING', code: 'QUALITY_GATE_BLOCKED',
        message: gate.summary || `质量门禁阻断：${gate.blocking_count} 件货物存在问题`,
      })
    }
    for (const [row, i] of safeList(gate.blocking).map((r, idx) => [r, idx] as const)) {
      const codes = Array.isArray(row.codes) ? row.codes.map(String) : []
      alerts.push({
        key: `gate:blocking:${String(row.package_id ?? i)}:${codes.join(',')}`,
        severity: 'BLOCKING', code: codes[0] || 'PACKAGE_BLOCKING',
        message: String(row.message ?? '该货物存在阻断性问题'),
        packageId: row.package_id != null ? String(row.package_id) : undefined,
        codes,
      })
    }
    for (const [row, i] of safeList(gate.conditional).map((r, idx) => [r, idx] as const)) {
      const codes = Array.isArray(row.codes) ? row.codes.map(String) : []
      // CONDITIONAL（缺重量 / 口径未确认）在后端是**故意放行**的既有业务政策：
      // 真实箱单普遍如此，拦掉会让系统无法使用。这里只展示，不强制确认。
      alerts.push({
        key: `gate:conditional:${String(row.package_id ?? i)}:${codes.join(',')}`,
        severity: 'WARNING', code: codes[0] || 'PACKAGE_CONDITIONAL',
        message: String(row.message ?? '该货物结论带条件（数据不完整）'),
        packageId: row.package_id != null ? String(row.package_id) : undefined,
        codes,
      })
    }
  }

  // Free-form blocking reasons from the parser (dedupe by code+message).
  const seen = new Set(alerts.map((a) => `${a.code}|${a.message}`))
  for (const [row, i] of safeList(parsed.blocking_reasons).map((r, idx) => [r, idx] as const)) {
    const code = String(row.code ?? 'BLOCKING')
    const message = String(row.message ?? '存在阻断性问题')
    const sig = `${code}|${message}`
    if (seen.has(sig)) continue
    seen.add(sig)
    alerts.push({ key: `parser:blocking:${i}:${code}`, severity: 'BLOCKING', code, message })
  }

  for (const [row, i] of safeList(parsed.warnings).map((r, idx) => [r, idx] as const)) {
    const code = String(row.code ?? 'WARNING')
    const message = String(row.message ?? '解析告警')
    // A warning duplicated as a gate conditional is already shown with a higher severity.
    if (seen.has(`${code}|${message}`)) continue
    seen.add(`${code}|${message}`)
    // Only an explicit, source-declared confirmation flag escalates to NEEDS_REVIEW.
    const requiresConfirmation = row.requires_confirmation === true
    alerts.push({
      key: `parser:warning:${i}:${code}`,
      severity: requiresConfirmation ? 'NEEDS_REVIEW' : 'WARNING',
      code, message,
    })
  }

  if (parsed.parse_status && parsed.parse_status !== 'OK') {
    alerts.push({
      key: 'parser:status', severity: 'INFO', code: 'PARSE_STATUS',
      message: `解析状态：${parsed.parse_status}`,
    })
  }

  return alerts.sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity])
}

/** Whether the operator must acknowledge NEEDS_REVIEW alerts before solving. */
export function needsReview(alerts: ParseAlert[]): boolean {
  return alerts.some((a) => a.severity === 'NEEDS_REVIEW')
}

/** A BLOCKING finding can never be acknowledged away — only the server can clear it. */
export function isBlocked(alerts: ParseAlert[]): boolean {
  return alerts.some((a) => a.severity === 'BLOCKING')
}
