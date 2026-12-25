/**
 * 实验室货物清单来源（`resolveLabCargoSource`）。
 *
 * 这条测试对应一个真实故障（2026-12-07 用户快照）：
 * 页面解析的是 `绿.xlsx`（ZY-7…ZY-32，26 件），而打开的正式方案来自 `新白.xlsx`
 * （XY-7…XY-25 与 DLLS-1…DLLS-11，30 件）。实验室把页面的 26 件当货物清单，用户手工装满 25 件
 * 之后，服务端业务校验逐件核对 `cargo_id`，一件都对不上 → `LAB_CARGO_NOT_IN_PLAN`
 * → 整份实验结论只能是 `BUSINESS_UNKNOWN`。
 *
 * 规则：清单只认 Plan 快照的 `cargo_packages`；页面解析结果仅在该快照没有清单
 * 时兜底，且必须明写"这些货不属于该方案"。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { labRebuildBlocker, resolveLabCargoSource } from '../src/components/loading3d/lab/labCargoSource.ts'

const pkg = (id: string, over: Record<string, unknown> = {}) => ({
  package_id: id,
  cargo_name: '木箱',
  length_mm: 900,
  width_mm: 900,
  height_mm: 800,
  weight_kg: 500,
  ...over,
})

/** 新白.xlsx 的 Plan 清单：XY-7…XY-9 + DLLS-1…2。 */
const PLAN_ROWS = [
  pkg('XY-7'), pkg('XY-8'), pkg('XY-9'), pkg('DLLS-1'), pkg('DLLS-2'),
]
/** 绿.xlsx 的页面解析结果：ZY-7…ZY-10。 */
const PARSE_ROWS = [pkg('ZY-7'), pkg('ZY-8'), pkg('ZY-9'), pkg('ZY-10')]

test('同一份文件：清单取方案，且不提醒', () => {
  const src = resolveLabCargoSource({ planPackages: PLAN_ROWS, parsePackages: PLAN_ROWS })
  assert.equal(src.from, 'plan')
  assert.equal(src.same_ids, true)
  assert.equal(src.note, null)
  assert.deepEqual(src.packages.map((r) => r.package_id), ['XY-7', 'XY-8', 'XY-9', 'DLLS-1', 'DLLS-2'])
})

test('不同源：清单仍取方案，并明写两边件数', () => {
  const src = resolveLabCargoSource({
    planPackages: PLAN_ROWS, parsePackages: PARSE_ROWS, parseLabel: '绿.xlsx',
  })
  assert.equal(src.from, 'plan')
  assert.equal(src.same_ids, false)
  // 关键：交给实验室的必须是方案里的货，不是页面解析出来的那批。
  assert.deepEqual(src.packages.map((r) => r.package_id), ['XY-7', 'XY-8', 'XY-9', 'DLLS-1', 'DLLS-2'])
  assert.equal(src.plan_count, 5)
  assert.equal(src.parse_count, 4)
  assert.match(src.note ?? '', /正式方案（5 件）/)
  assert.match(src.note ?? '', /「绿\.xlsx」（4 件）/)
  assert.match(src.note ?? '', /不是同一份清单/)
})

test('不同源但件数相同：靠 id 判定，不能因为件数一致就放过', () => {
  const src = resolveLabCargoSource({
    planPackages: [pkg('ZY-7'), pkg('ZY-8')],
    parsePackages: [pkg('XY-7'), pkg('XY-8')],
  })
  assert.equal(src.same_ids, false)
  assert.notEqual(src.note, null)
})

test('顺序不同但 id 集合相同：视为同源', () => {
  const src = resolveLabCargoSource({
    planPackages: [pkg('A-1'), pkg('A-2'), pkg('A-3')],
    parsePackages: [pkg('A-3'), pkg('A-1'), pkg('A-2')],
  })
  assert.equal(src.same_ids, true)
  assert.equal(src.note, null)
})

test('方案里 id 重复：判不同源（同一件货不能出现两次）', () => {
  const src = resolveLabCargoSource({
    planPackages: [pkg('A-1'), pkg('A-1')],
    parsePackages: [pkg('A-1')],
  })
  assert.equal(src.same_ids, false)
  assert.notEqual(src.note, null)
})

test('老方案没有 cargo_packages：退回页面解析结果，并明写不属于该方案', () => {
  const src = resolveLabCargoSource({ planPackages: [], parsePackages: PARSE_ROWS })
  assert.equal(src.from, 'parse')
  assert.equal(src.plan_count, 0)
  assert.equal(src.packages.length, 4)
  assert.match(src.note ?? '', /没有货物清单/)
  assert.match(src.note ?? '', /不属于该方案/)
  assert.match(src.note ?? '', /只能是未知/)
})

test('两边都没有货物：不提醒，也不编造清单', () => {
  const src = resolveLabCargoSource({ planPackages: null, parsePackages: undefined })
  assert.equal(src.from, 'parse')
  assert.equal(src.packages.length, 0)
  assert.equal(src.note, null)
})

test('没有 id 的行被剔除：对不上方案的行不能进实验', () => {
  const src = resolveLabCargoSource({
    planPackages: [pkg('XY-7'), { cargo_name: '没有 id 的脏行' }],
    parsePackages: [pkg('XY-7')],
  })
  assert.equal(src.plan_count, 1)
  assert.equal(src.packages.length, 1)
  // 脏行被剔除后两边集合一致，不该再报"不同源"。
  assert.equal(src.same_ids, true)
  assert.equal(src.note, null)
})

test('cargo_id 也认：方案快照两种字段名都出现过', () => {
  const src = resolveLabCargoSource({
    planPackages: [{ cargo_id: 'XY-7', length_mm: 900 }],
    parsePackages: [{ package_id: 'XY-7' }],
  })
  assert.equal(src.plan_count, 1)
  assert.equal(src.same_ids, true)
})

/**
 * 「用当前箱单新建方案」的前置条件。
 *
 * 池子跟着箱单变，只能靠新建方案；而新建方案必须回指到一次真实的解析会话，
 * 服务端不接受前端兜里的货物清单。条件不满足时要能给出一句人话原因。
 */
test('重建方案：有解析会话且有可用货物时才放行', () => {
  assert.equal(labRebuildBlocker({ parseSessionId: 'ps-1', parseCount: 26 }), null)
})

test('重建方案：没有解析会话 → 给原因，不给按钮', () => {
  const reason = labRebuildBlocker({ parseSessionId: null, parseCount: 26 })
  assert.match(reason ?? '', /解析会话/)
  // 必须指路到哪儿去补，而不是只说"不行"。
  assert.match(reason ?? '', /基础装箱/)
})

test('重建方案：解析结果 0 件 → 不新建空方案', () => {
  const reason = labRebuildBlocker({ parseSessionId: 'ps-1', parseCount: 0 })
  assert.match(reason ?? '', /0 件/)
  assert.match(reason ?? '', /空方案/)
})

test('重建方案：件数来自可用行数，脏行不算（与 parse_count 同口径）', () => {
  const src = resolveLabCargoSource({
    planPackages: [pkg('XY-7')],
    parsePackages: [{ cargo_name: '没有 id 的脏行' }],
  })
  assert.equal(src.parse_count, 0)
  // 只剩脏行时，页面其实等于没有可用货物，不该放行重建。
  assert.match(labRebuildBlocker({ parseSessionId: 'ps-1', parseCount: src.parse_count }) ?? '', /0 件/)
})
