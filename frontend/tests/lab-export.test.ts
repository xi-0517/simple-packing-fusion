/**
 * 实验快照导出 · 纯函数测试
 *
 * 这份文件是人工满载成果唯一的出口（实验室不落库、不写 localStorage），
 * 所以它的正确性等于"成果能不能被后人复现"。重点验三件事：
 *   1. 导出的 XYZ 与场景完全一致，不是标签的屏幕坐标；
 *   2. 支撑关系按**当前**布局重算，不抄过期的 landing；
 *   3. 文件自带"这是实验、不是正式方案"的标记，下游不可能误用。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  LAB_EXPORT_SCHEMA, buildLabExport, labExportFilename, labPdfFilename,
} from '../src/components/loading3d/lab/labExport.ts'
import {
  createLabSession, snapshotOf, stageOut, undoSession,
} from '../src/components/loading3d/lab/labSession.ts'

const interior = { code: '40GP', length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const coord = (id: string, x: number, y: number, z: number, h = 700): Record<string, unknown> => ({
  cargo_id: id, cargo_name: `货-${id}`,
  x, y, z, length_mm: 1000, width_mm: 1000, height_mm: h,
  mass_kg: 100, mass_basis: 'gross', rotated: false,
})

const pkg = (id: string, h = 700): Record<string, unknown> => ({
  cargo_id: id, cargo_name: `货-${id}`,
  length_mm: 1000, width_mm: 1000, height_mm: h, gross_weight_kg: 100,
})

function sessionWith(placed: Array<Record<string, unknown>>, pool: Array<Record<string, unknown>>) {
  return createLabSession({
    id: 'lab-test', slot: 0, code: '40GP', interior,
    coords: placed, packages: [...placed, ...pool],
  })
}

const base = (s: ReturnType<typeof sessionWith>, extra: Partial<Parameters<typeof buildLabExport>[0]> = {}) =>
  buildLabExport({
    planId: 'plan-1', planHash: 'hash-abc', slot: 0, interior, session: s,
    now: new Date('2026-12-04T04:00:00.000Z'), ...extra,
  })

test('导出件数与场景一致，且每件 XYZ 逐字相同', () => {
  const s = sessionWith([
    coord('A', 0, 0, 0),
    coord('B', 1000, 0, 0),
    coord('C', 0, 0, 700),
  ], [pkg('D')])
  const out = base(s)

  assert.equal(out.summary.placed_count, 3)
  assert.equal(out.summary.pool_count, 1)
  assert.equal(out.placements.length, 3)
  for (const p of s.placements) {
    const got = out.placements.find((x) => x.package_id === p.id)!
    assert.ok(got, `${p.id} 必须出现在导出里`)
    assert.equal(got.x_mm, p.x)
    assert.equal(got.y_mm, p.y)
    assert.equal(got.z_mm, p.z)
  }
})

test('导出的是真实坐标，不是标签屏幕坐标（Z 必须来自布局）', () => {
  const s = sessionWith([coord('A', 1200, 340, 0), coord('B', 1200, 340, 700)], [])
  const out = base(s)
  const a = out.placements.find((p) => p.package_id === 'A')!
  const b = out.placements.find((p) => p.package_id === 'B')!
  assert.equal(a.z_mm, 0)
  assert.equal(b.z_mm, 700)
  // 两件 X/Y 相同、Z 不同：如果谁把屏幕坐标写进来，这两个数会几乎一样。
  assert.equal(a.x_mm, b.x_mm)
  assert.notEqual(a.z_mm, b.z_mm)
})

test('支撑关系按当前布局重算：叠放件支撑率 1，底层件 on_floor', () => {
  const s = sessionWith([coord('A', 0, 0, 0, 700), coord('B', 0, 0, 700, 700)], [])
  const out = base(s)
  const a = out.placements.find((p) => p.package_id === 'A')!
  const b = out.placements.find((p) => p.package_id === 'B')!
  assert.equal(a.on_floor, true)
  assert.equal(b.on_floor, false)
  assert.equal(b.support_ratio, 1)
  assert.deepEqual(b.support_ids, ['A'])
})

test('支撑关系不抄过期 landing：抽出下层后上层支撑率必须归零', () => {
  const s = sessionWith([coord('A', 0, 0, 0, 700), coord('B', 0, 0, 700, 700)], [])
  // 伪造一个"落位时支撑良好"的 landing，再把 A 从布局里拿掉（模拟抽出）。
  const stale = {
    ...s,
    placements: s.placements
      .filter((p) => p.id !== 'A')
      .map((p) => ({ ...p, landing: { contactIds: ['A'], onFloor: false, supportRatio: 1, status: 'CANDIDATE' as const, note: '旧结论' } })),
  }
  const out = base(stale)
  const b = out.placements.find((p) => p.package_id === 'B')!
  assert.equal(b.support_ratio, 0, 'A 已经不在了，支撑率不能还是 1')
  assert.deepEqual(b.support_ids, [])
  assert.equal(b.landing_status, 'CANDIDATE', 'landing 原值可保留，但不能拿来当支撑率')
})

test('文件头明确标注这是实验快照，不是正式方案', () => {
  const out = base(sessionWith([coord('A', 0, 0, 0)], []))
  assert.equal(out.schema, LAB_EXPORT_SCHEMA)
  assert.equal(out.kind, 'LAB_EXPERIMENT')
  assert.match(out.warning, /不是正式装柜方案/)
  assert.match(out.warning, /Validator/)
})

test('方案标识、柜型、内尺寸完整带上', () => {
  const out = base(sessionWith([coord('A', 0, 0, 0)], []))
  assert.equal(out.plan.plan_id, 'plan-1')
  assert.equal(out.plan.plan_hash, 'hash-abc')
  assert.equal(out.plan.container_code, '40GP')
  assert.deepEqual(out.plan.interior, { length_mm: 5850, width_mm: 2350, height_mm: 2350 })
})

test('体积与利用率按占位尺寸计算，空柜为 0 不除零', () => {
  const one = base(sessionWith([coord('A', 0, 0, 0, 1000)], []))
  assert.equal(one.placements[0].volume_m3, 1)
  assert.ok(one.summary.volume_utilization > 0 && one.summary.volume_utilization < 1)

  const empty = base(sessionWith([], [pkg('X')]))
  assert.equal(empty.summary.placed_count, 0)
  assert.equal(empty.summary.volume_utilization, 0)
})

test('待装池与状态表完整保留（含 RETURNED）', () => {
  const s = sessionWith([coord('A', 0, 0, 0)], [pkg('B'), pkg('C')])
  const out = base(s)
  assert.deepEqual(out.pool.map((p) => p.package_id).sort(), ['B', 'C'])
  assert.equal(out.states.A, 'LAB_PLACED')
  assert.equal(out.states.B, 'AVAILABLE')
})

test('基线件数与快照步数可用于区分"人工新装入"与"原有"', () => {
  let s = sessionWith([coord('A', 0, 0, 0)], [pkg('B')])
  s = snapshotOf(s, '抽出 A')
  const out = base(s)
  assert.deepEqual(out.baseline_ids, ['A'])
  assert.equal(out.summary.history_steps, 1)
  assert.deepEqual(out.summary.history_labels, ['抽出 A'])
})

test('业务结论快照带上 status 与错误码，缺省时为 null', () => {
  const s = sessionWith([coord('A', 0, 0, 0)], [])
  const none = base(s)
  assert.equal(none.business, null)

  const withBiz = base(s, {
    business: {
      status: 'BUSINESS_INFEASIBLE', severity: 'customer', reason: 'MIN_LAYERS',
      message: '层数不足', placed_count: 1,
      hard_error_codes: [], customer_error_codes: ['CUSTOMER_MIN_LAYERS_VIOLATED'],
      warning_codes: [], support: { min_support_ratio: 0.9, source: 'profile' },
      findings: [],
    },
  })
  assert.equal(withBiz.business?.status, 'BUSINESS_INFEASIBLE')
  assert.deepEqual(withBiz.business?.customer_error_codes, ['CUSTOMER_MIN_LAYERS_VIOLATED'])
  assert.equal(withBiz.business?.min_support_ratio, 0.9)
})

test('导出不改动会话（纯函数），撤销栈不受影响', () => {
  let s = sessionWith([coord('A', 0, 0, 0)], [pkg('B')])
  s = snapshotOf(s, '抽出 A')
  const before = JSON.stringify(s)
  base(s)
  assert.equal(JSON.stringify(s), before)
  const undone = undoSession(s, 'lab-2')
  assert.equal(undone.label, '抽出 A')
})

test('文件名含柜型、件数与时间，可区分多次实验', () => {
  const out = base(sessionWith([coord('A', 0, 0, 0), coord('B', 1000, 0, 0)], []))
  const name = labExportFilename(out)
  assert.match(name, /^lab-40GP-2pcs-\d{8}-\d{6}\.json$/)
})

// ---------------------------------------------------------------------------
// PDF 报告用的补充字段（Gate 49.4）
// ---------------------------------------------------------------------------

test('未声明质量导出为 null，不冒充 0 kg，并计入 mass_unknown_count', () => {
  // 会话层把缺失的 mass 折成 0；报告若原样打印，读的人会以为这件货真的没重量。
  const noMass = { cargo_id: 'N', cargo_name: '无重量', x: 2000, y: 0, z: 0,
    length_mm: 1000, width_mm: 1000, height_mm: 700, rotated: false }
  const s = sessionWith([coord('A', 0, 0, 0), noMass], [])
  const out = base(s)

  const a = out.placements.find((p) => p.package_id === 'A')!
  const n = out.placements.find((p) => p.package_id === 'N')!
  assert.equal(a.gross_weight_kg, 100)
  assert.equal(n.gross_weight_kg, null, '缺质量必须是 null，不能是 0')
  assert.equal(out.summary.mass_unknown_count, 1)
  assert.equal(out.summary.placed_mass_kg, 100, '合计只加有质量的件')
})

test('暂存条目带 staging_sz_mm，能区分台面与叠层', () => {
  const s = sessionWith([coord('A', 0, 0, 0)], [])
  const withStaged = stageOut(s, {
    id: 'A', name: 'A', sx: 400, sy: 300, sz: 700,
    length_mm: 1000, width_mm: 1000, height_mm: 700, mass_kg: 100, rotated: false, at: 1,
  })
  const out = base(withStaged)
  assert.equal(out.staged.length, 1)
  assert.equal(out.staged[0].staging_sz_mm, 700)
  assert.equal(out.staged[0].staging_sx_mm, 400)
})

test('PDF 文件名与 JSON 同源但可区分，避免两种导出混放', () => {
  const out = base(sessionWith([coord('A', 0, 0, 0), coord('B', 1000, 0, 0)], []))
  const json = labExportFilename(out)
  const pdf = labPdfFilename(out)
  assert.match(pdf, /^lab-40GP-2pcs-\d{8}-\d{6}-装箱报告\.pdf$/)
  assert.equal(json.replace(/\.json$/, ''), pdf.replace(/-装箱报告\.pdf$/, ''))
})

// ---------------------------------------------------------------------------
// V4 Phase A1 — 净重/未标注不得冒充毛重
// ---------------------------------------------------------------------------

test('A1: 净重货物 gross_weight_kg 为 null，但 planning_mass_kg 保留真实质量', () => {
  const netCoord = { ...coord('NET', 0, 0, 0), mass_basis: 'net', mass_kg: 88 }
  const s = sessionWith([netCoord], [])
  const out = base(s)
  const p = out.placements.find((x) => x.package_id === 'NET')!
  assert.equal(p.weight_semantics, 'net')
  assert.equal(p.gross_weight_kg, null, '净重绝不能进 gross_weight_kg')
  assert.equal(p.planning_mass_kg, 88, '配重仍要用真实质量 88kg')
})

test('A1: 未标注 / 估算 / 行净重合计都不是已确认毛重', () => {
  const bases = ['package_total_unlabelled', 'estimated', 'line_total_net', '']
  for (const basis of bases) {
    const c = { ...coord('X', 0, 0, 0), mass_basis: basis, mass_kg: 50 }
    const out = base(sessionWith([c], []))
    const p = out.placements[0]
    assert.equal(p.gross_weight_kg, null, `${basis} 不得冒充毛重`)
    assert.equal(p.planning_mass_kg, 50)
  }
})

test('A1: 只有 gross / line_total_gross 才进入 gross_weight_kg', () => {
  for (const basis of ['gross', 'line_total_gross']) {
    const c = { ...coord('G', 0, 0, 0), mass_basis: basis, mass_kg: 60 }
    const out = base(sessionWith([c], []))
    assert.equal(out.placements[0].gross_weight_kg, 60, basis)
  }
})

test('A1: summary 区分配重合计与已确认毛重件数', () => {
  const gross = { ...coord('G', 0, 0, 0), mass_basis: 'gross', mass_kg: 60 }
  const net = { ...coord('N', 1000, 0, 0), mass_basis: 'net', mass_kg: 40 }
  const out = base(sessionWith([gross, net], []))
  assert.equal(out.summary.placed_mass_kg, 100, '配重合计=60+40')
  assert.equal(out.summary.verified_gross_count, 1, '只有 1 件是已确认毛重')
  assert.equal(out.summary.mass_unknown_count, 0, '两件都有配重质量')
})
