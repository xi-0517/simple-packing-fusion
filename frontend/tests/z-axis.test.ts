/**
 * Gate M1-A · Z 轴高度控制纯函数 · 单测
 *
 * 这一层要证明的不是"能算出一个数字"，而是：
 *   1. 非法输入被**明确拒绝**，绝不静默夹紧成 0 或上限；
 *   2. 物理包络只回答"不穿柜底/柜顶"，不等于"这个高度能放"；
 *   3. 被挡时能分清柜顶 / 柜底 / 某件货，且不把 X/Y 的阻挡误报成 Z；
 *   4. 未识别挡路者时不为用户编造一个 id。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  Z_STEPS_MM, ceilingGapText, clampZ, describeZBlock, geometricZRange, heightGaugeModel,
  parseHeightInput, stepDelta, zBlockOf,
} from '../src/components/loading3d/lab/zAxis.ts'

test('步长集合就是 UI 展示的 1/5/10/25/50', () => {
  assert.deepEqual([...Z_STEPS_MM], [1, 5, 10, 25, 50])
})

test('合法高度：去空格、取整到毫米', () => {
  const a = parseHeightInput(' 850.4 ', 2350)
  assert.equal(a.ok, true)
  assert.equal(a.ok && a.value, 850)
  const b = parseHeightInput(1200, 2350)
  assert.equal(b.ok, true)
  assert.equal(b.ok && b.value, 1200)
})

test('非法输入逐类拒绝，且不返回任何数值', () => {
  const cases: Array<[unknown, string]> = [
    ['', 'EMPTY'],
    ['   ', 'EMPTY'],
    [null, 'EMPTY'],
    ['1200mm', 'NOT_NUMERIC'],
    ['1.2e3', 'NOT_NUMERIC'],
    ['12,00', 'NOT_NUMERIC'],
    ['abc', 'NOT_NUMERIC'],
    [Number.NaN, 'NOT_FINITE'],
    [Number.POSITIVE_INFINITY, 'NOT_FINITE'],
    [-5, 'NEGATIVE'],
    ['-5', 'NEGATIVE'],
    [2351, 'OUT_OF_RANGE'],
  ]
  for (const [raw, reason] of cases) {
    const r = parseHeightInput(raw as never, 2350)
    assert.equal(r.ok, false, `${String(raw)} 应被拒绝`)
    assert.equal(r.ok === false && r.reason, reason, `${String(raw)} 原因应为 ${reason}`)
    assert.ok(r.ok === false && r.message.length > 0)
  }
})

test('超出范围不夹紧：报错而不是"悄悄改成 2350"', () => {
  const r = parseHeightInput(9999, 2350)
  assert.equal(r.ok, false)
  // 消息里必须出现真实上限，用户才知道该填多少
  assert.match(r.ok === false ? r.message : '', /2350/)
})

test('物理包络：柜内净高 − 货物高度，且不会为负', () => {
  assert.deepEqual(geometricZRange(2350, 600), { min: 0, max: 1750 })
  assert.deepEqual(geometricZRange(2350, 2350), { min: 0, max: 0 })
  // 货比柜还高：包络退化到 0，不能给出负上限
  assert.deepEqual(geometricZRange(2350, 3000), { min: 0, max: 0 })
})

test('clampZ 只用于显示边界，非有限值落到下界', () => {
  assert.equal(clampZ(9999, { min: 0, max: 1750 }), 1750)
  assert.equal(clampZ(-1, { min: 0, max: 1750 }), 0)
  assert.equal(clampZ(Number.NaN, { min: 0, max: 1750 }), 0)
})

test('stepDelta：方向 × 步长，非法步长退化为 0 而不是 NaN', () => {
  assert.equal(stepDelta(5, 1), 5)
  assert.equal(stepDelta(5, -1), -5)
  assert.equal(stepDelta(-5, 1), 5) // 绝对值：方向由参数决定
  assert.equal(stepDelta(Number.NaN, 1), 0)
})

test('zBlockOf：只认 z 轴，X/Y 的阻挡不得冒充高度阻挡', () => {
  assert.equal(zBlockOf(undefined), null)
  assert.equal(zBlockOf([]), null)
  // 水平移动被柜壁挡住 → 不是 Z 的事
  assert.equal(zBlockOf([{ axis: 'x', dir: 1, byId: null }]), null)
  assert.deepEqual(zBlockOf([{ axis: 'z', dir: 1, byId: null }]),
    { limit: 'TOP', byId: null })
  assert.deepEqual(zBlockOf([{ axis: 'z', dir: -1, byId: null }]),
    { limit: 'BOTTOM', byId: null })
  assert.deepEqual(zBlockOf([{ axis: 'z', dir: 1, byId: 'JS-2' }]),
    { limit: 'CARGO', byId: 'JS-2' })
})

test('describeZBlock：未被挡时说清实际到达值', () => {
  const v = describeZBlock(null, 1200, 1200)
  assert.equal(v.limit, null)
  assert.match(v.text, /1200/)
  assert.equal(v.canSmartLift, false)
})

test('describeZBlock：柜顶/柜底说清差多少，且不建议智能搬运', () => {
  const top = describeZBlock({ limit: 'TOP', byId: null }, 2000, 1750)
  assert.equal(top.limit, 'TOP')
  assert.match(top.text, /柜顶/)
  assert.match(top.detail ?? '', /250/)
  assert.equal(top.canSmartLift, false)

  const bottom = describeZBlock({ limit: 'BOTTOM', byId: null }, 0, 40)
  assert.match(bottom.text, /柜底/)
  assert.equal(bottom.canSmartLift, false)
})

test('describeZBlock：被货挡住时点名 byId 并建议智能搬运', () => {
  const v = describeZBlock({ limit: 'CARGO', byId: 'PKG-07' }, 1200, 980)
  assert.match(v.text, /PKG-07/)
  assert.match(v.detail ?? '', /220/)
  assert.equal(v.canSmartLift, true)
  assert.equal(v.byId, 'PKG-07')
})

test('describeZBlock：未识别挡路者时不编造 id', () => {
  const v = describeZBlock({ limit: 'CARGO', byId: null }, 1200, 980)
  assert.equal(v.byId, null)
  // 不能出现"被 undefined 挡住"这类被拼出来的假名字
  assert.doesNotMatch(v.text, /undefined|null|NaN/)
})

// ─────────────────── Gate Z7 · 高度尺模型（底面 / 顶面分开） ───────────────────

test('高度尺：顶面 = 底面 + 货物真实高度，不是把底面当顶面', () => {
  const g = heightGaugeModel({ interiorHeightMm: 2350, boxHeightMm: 900, bottomMm: 0 })
  assert.equal(g.bottomMm, 0)
  assert.equal(g.topFaceMm, 900)
  assert.equal(g.ceilingGapMm, 1450)
  // 几何上限 = 净高 − 货高；与"当前可达"是两件事
  const geom = g.marks.find((m) => m.key === 'geomMax')!
  assert.equal(geom.mm, 1450)
})

test('高度尺：底面线与顶面线位置不同，且都按净高归一化', () => {
  const g = heightGaugeModel({ interiorHeightMm: 2000, boxHeightMm: 500, bottomMm: 1000 })
  const bottom = g.marks.find((m) => m.key === 'bottom')!
  const face = g.marks.find((m) => m.key === 'topFace')!
  assert.equal(bottom.at, 0.5)
  assert.equal(face.at, 0.75)
  assert.ok(face.at > bottom.at)
})

test('高度尺：顶部余量可为负且如实显示，不夹成 0', () => {
  const over = heightGaugeModel({ interiorHeightMm: 2350, boxHeightMm: 900, bottomMm: 1800 })
  assert.equal(over.ceilingGapMm, -350)
  assert.match(ceilingGapText(over.ceilingGapMm), /已越出柜顶 350/)
  const fit = heightGaugeModel({ interiorHeightMm: 2350, boxHeightMm: 900, bottomMm: 0 })
  assert.match(ceilingGapText(fit.ceilingGapMm), /顶部余量 1450/)
  assert.match(ceilingGapText(0), /贴柜顶/)
})

test('高度尺：目标与可达是两条独立线，不合并成一个数', () => {
  const g = heightGaugeModel({
    interiorHeightMm: 2350, boxHeightMm: 900, bottomMm: 0,
    requestedZ: 1600, allowedZ: 980,
  })
  const req = g.marks.find((m) => m.key === 'request')!
  const alw = g.marks.find((m) => m.key === 'allowed')!
  assert.equal(req.mm, 1600)
  assert.equal(alw.mm, 980)
  assert.notEqual(req.at, alw.at)
})

test('高度尺：越界值画在端点上但文案保留真值（不静默夹紧语义）', () => {
  const g = heightGaugeModel({ interiorHeightMm: 1000, boxHeightMm: 100, bottomMm: 0, requestedZ: 5000 })
  const req = g.marks.find((m) => m.key === 'request')!
  assert.equal(req.at, 1)
  assert.equal(req.clamped, true)
  assert.equal(req.mm, 5000)
})

test('高度尺：净高为 0 或非有限时不产生 NaN 比例', () => {
  for (const H of [0, -100, NaN]) {
    const g = heightGaugeModel({ interiorHeightMm: H, boxHeightMm: 900, bottomMm: 0 })
    for (const m of g.marks) {
      assert.equal(Number.isFinite(m.at), true, `净高 ${H} 时 ${m.key}.at 应为有限值`)
      assert.ok(m.at >= 0 && m.at <= 1)
    }
  }
})
