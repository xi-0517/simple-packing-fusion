/**
 * 三维物理操控实验室 · 叠放与承载率（纯函数）
 *
 * 这一组对应现场反馈：「下二层我需要，但同尺寸的货从斜视角看明明放上去了，
 * 却报承载率不足」。根因不是视觉渲染错，而是**判定用精确重合**：
 * 客户口径要求支撑率 100%，两件同规格的货横向错开 20 mm 就有 20 mm 悬空，
 * 支撑率掉到 98% → 判"支撑不足"。
 *
 * 所以这里验三件事，缺一不可：
 *   1. 不对齐时确实会判不足（先把问题量化，证明修的是真问题）；
 *   2. 对齐后同尺寸叠二层支撑率必须是 100%，三层同理；
 *   3. 对齐只在容差内发生，超容差/会撞别的货/会越界时必须明确拒绝。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  firstContactZ, seatOnSupportBelow, supportBelow, type LabBox, type LabInterior,
} from '../src/components/loading3d/lab/labMath.ts'
import { checkPose, HEIGHT_EPS, supportInfo } from '../src/components/loading3d/poseCheck.ts'

const interior: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const box = (over: Partial<LabBox> & { id: string }): LabBox => ({
  x: 0, y: 0, z: 0, length_mm: 1200, width_mm: 1000, height_mm: 800, ...over,
})

/** LabBox -> poseCheck 口径（cargo_id + 占位尺寸）。 */
const asCargo = (b: LabBox) => ({
  cargo_id: b.id, x: b.x, y: b.y, z: b.z,
  length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
})

const ratioOf = (b: LabBox, others: LabBox[]) => checkPose(asCargo(b), others.map(asCargo), interior).supportRatio

test('同尺寸叠二层：横向错 20 mm，支撑率就掉到不足 100%（这是现场问题的量化）', () => {
  const base = box({ id: 'A' })
  // 直接放在 A 顶上，但横向错开 20 mm。
  const upper = box({ id: 'B', x: 20, y: 0, z: 800 })
  const ratio = ratioOf(upper, [base])
  assert.ok(ratio < 1 - 1e-6, `错 20 mm 时支撑率应小于 100%，实际 ${ratio}`)
  assert.ok(ratio > 0.97, `错 20 mm 不应判成完全悬空，实际 ${ratio}`)
})

test('落位对齐：错 60 mm 时贴齐到下方顶面，支撑率回到 100%', () => {
  const base = box({ id: 'A' })
  const upper = box({ id: 'B', x: 60, y: -40, z: 1000 })
  const seat = seatOnSupportBelow(upper, [base], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, true, `应当对齐：${seat.reason}`)
  assert.equal(seat.supportId, 'A')
  assert.deepEqual([seat.x, seat.y, seat.z], [0, 0, 800])
  assert.deepEqual([Math.round(seat.dx), Math.round(seat.dy)], [-60, 40])
  assert.equal(ratioOf({ ...upper, x: seat.x, y: seat.y, z: seat.z }, [base]), 1)
})

test('落位对齐：超出容差就明确拒绝，不偷偷挪货', () => {
  const base = box({ id: 'A' })
  const upper = box({ id: 'B', x: 300, y: 0, z: 1000 })
  const seat = seatOnSupportBelow(upper, [base], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, false)
  assert.equal(seat.supportId, 'A', '仍要告诉用户下方是谁，便于自己挪')
  assert.deepEqual([seat.x, seat.y, seat.z], [300, 0, 1000], '拒绝时坐标必须原样返回')
  assert.match(seat.reason, /错开/)
})

test('落位对齐：同尺寸三层，顶层贴到第二层顶面（1600）', () => {
  // 用 400 mm 高的箱子：五层也只有 2000 mm，20GP 内高 2350 放得下。
  const a = box({ id: 'A', height_mm: 400 })
  const b = box({ id: 'B', z: 400, height_mm: 400 })
  const c = box({ id: 'C', x: 40, y: 30, z: 1200, height_mm: 400 })
  const seat = seatOnSupportBelow(c, [a, b], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, true, seat.reason)
  assert.equal(seat.supportId, 'B', '最近的支撑应当是第二层，不是柜底那一件')
  assert.equal(seat.z, 800)
  assert.equal(ratioOf({ ...c, x: seat.x, y: seat.y, z: seat.z }, [a, b]), 1)
})

test('落位对齐：放不下就明确说不越界，不硬塞（20GP 叠三层 800 高 = 2400 > 2350）', () => {
  const a = box({ id: 'A' })
  const b = box({ id: 'B', z: 800 })
  const c = box({ id: 'C', x: 40, z: 2000 })
  const seat = seatOnSupportBelow(c, [a, b], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, false)
  assert.match(seat.reason, /净空|重叠/)
  assert.deepEqual([seat.x, seat.y, seat.z], [40, 0, 2000], '拒绝时不得改动坐标')
})

test('落位对齐：小件放到大件上时居中/靠边都算齐平（支撑率 100%）', () => {
  const base = box({ id: 'A', length_mm: 1200, width_mm: 1000 })
  const small = box({ id: 'S', x: 30, y: 20, z: 900, length_mm: 600, width_mm: 400 })
  const seat = seatOnSupportBelow(small, [base], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, true, seat.reason)
  assert.equal(seat.z, 800)
  // 落在支撑范围内任意位置都应是 100%：支撑面比底面大。
  assert.equal(ratioOf({ ...small, x: seat.x, y: seat.y, z: seat.z }, [base]), 1)
})

test('落位对齐：同高并列的两件，压在哪件多就对齐哪件', () => {
  const left = box({ id: 'L', x: 0 })
  const right = box({ id: 'R', x: 1200 })
  const upper = box({ id: 'U', x: 1150, y: 0, z: 1000 }) // 主要压在 R 上（重叠 1150）
  const seat = seatOnSupportBelow(upper, [left, right], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, true, seat.reason)
  assert.equal(seat.supportId, 'R')
  assert.equal(seat.x, 1200)
  assert.equal(ratioOf({ ...upper, x: seat.x, y: seat.y, z: seat.z }, [left, right]), 1)
})

test('落位对齐：下方什么都没有时不做任何事', () => {
  const upper = box({ id: 'A', x: 400, y: 300, z: 1500 })
  const seat = seatOnSupportBelow(upper, [], interior, { toleranceMm: 80 })
  assert.equal(seat.ok, false)
  assert.equal(seat.supportId, null)
  assert.deepEqual([seat.x, seat.y, seat.z], [400, 300, 1500])
})

test('下方支撑识别：只认真正在下面且投影重叠的那一件', () => {
  const under = box({ id: 'U' })
  const side = box({ id: 'SIDE', x: 3000 })
  const upper = box({ id: 'T', x: 50, y: 50, z: 1000 })
  assert.equal(supportBelow(upper, [under, side])?.id, 'U')
  assert.equal(supportBelow(upper, [side]), null, '旁边那件不算支撑')
  // 头顶上的货不是"下方支撑"。
  const above = box({ id: 'ABOVE', z: 2000 })
  assert.equal(supportBelow(box({ id: 'T2', z: 1000 }), [above]), null)
})

test('同高判定：±1 mm 视为同一层（与后端 HEIGHT_EPS 一致）', () => {
  assert.equal(HEIGHT_EPS, 1.0)
  const left = box({ id: 'L', x: 0, length_mm: 600 })
  const right = box({ id: 'R', x: 600, length_mm: 600, height_mm: 799.4 })
  const upper = box({ id: 'U', z: 800, length_mm: 1200 })
  const info = supportInfo({ ...upper, fpX: 1200, fpY: 1000 }, [left, right].map(asCargo))
  assert.deepEqual(info.supportIds.sort(), ['L', 'R'], '差 0.6 mm 不得把右件排除在支撑之外')
  assert.equal(info.ratio, 1)
})

test('首次接触：对齐后从高处落下，停在下层顶面而不是穿过去', () => {
  const base = box({ id: 'A' })
  const upper = box({ id: 'B', x: 30, y: 0, z: 2000 })
  const seat = seatOnSupportBelow(upper, [base], interior, { toleranceMm: 80 })
  const contact = firstContactZ({ ...upper, x: seat.x, y: seat.y }, [base])
  assert.equal(contact.z, 800)
  assert.equal(contact.byId, 'A')
})
