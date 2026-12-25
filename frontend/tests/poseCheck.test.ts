/**
 * 拖动中的几何预检。
 *
 * 这一层只回答"几何上放不放得住"：越界、抢同一块空间、底面悬空。它不做
 * 承重/客户规则判定，也不写任何数据——所以这些用例全部是纯函数断言，不碰
 * 网络、不碰数据库。
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { checkPose, dropZ, footprint } from '../src/components/loading3d/poseCheck.ts'
import type { CargoBox, Interior } from '../src/components/loading3d/poseCheck.ts'

const BOX: Interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function cargo(over: Partial<CargoBox> & { cargo_id: string }): CargoBox {
  return { x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 900, ...over }
}

test('footprint 直接用占位尺寸，不按 rotated 二次交换', () => {
  // 后端 cargo_coordinates 给的 length/width 已经是"转完之后"的占位值；
  // 再交换一次就会把转 90° 的箱子算成另一种 footprint。
  assert.deepEqual(footprint({ length_mm: 800, width_mm: 1200 }), { fpX: 800, fpY: 1200 })
  const rotated = { length_mm: 800, width_mm: 1200, rotated: true }
  assert.deepEqual(footprint(rotated), { fpX: 800, fpY: 1200 })
})

test('柜底、四边都不越界的位姿判通过', () => {
  const v = checkPose(cargo({ cargo_id: 'A', x: 100, y: 100, z: 0 }), [], BOX)
  assert.equal(v.ok, true)
  assert.deepEqual(v.outOfBounds, [])
  assert.deepEqual(v.overlaps, [])
  assert.equal(v.supportRatio, 1)
})

test('超出柜内长度判 x 越界，且给出人话', () => {
  const v = checkPose(cargo({ cargo_id: 'A', x: 5000 }), [], BOX)
  assert.equal(v.ok, false)
  assert.deepEqual(v.outOfBounds, ['x'])
  assert.match(v.message, /超出柜内X方向/)
})

test('越界判定只用占位尺寸，rotated 标记不参与计算', () => {
  // 占位 2000 长、放在 4000：4000+2000=6000 > 5850，越界。
  const box = cargo({ cargo_id: 'A', x: 4000, length_mm: 2000, width_mm: 1000 })
  assert.deepEqual(checkPose(box, [], BOX).outOfBounds, ['x'])
  // 同一个占位尺寸、只是标了"转过 90°"，结论必须完全一样——尺寸不该被再转一次。
  const same = { ...box, rotated: true }
  assert.deepEqual(checkPose(same, [], BOX).outOfBounds, ['x'])
})

test('三轴都相交才算重叠；贴着侧面不算', () => {
  const a = cargo({ cargo_id: 'A', x: 1000, y: 0, z: 0 })
  const beside = cargo({ cargo_id: 'B', x: 2000, y: 0, z: 0 })      // 正好贴边
  const inside = cargo({ cargo_id: 'B', x: 1500, y: 0, z: 0 })      // 插进去一半
  assert.deepEqual(checkPose(a, [beside], BOX).overlaps, [])
  assert.deepEqual(checkPose(a, [inside], BOX).overlaps, ['B'])
})

test('摞在别人顶上不算重叠', () => {
  const bottom = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, height_mm: 900 })
  const top = cargo({ cargo_id: 'A', x: 0, y: 0, z: 900, height_mm: 800 })
  const v = checkPose(top, [bottom], BOX)
  assert.deepEqual(v.overlaps, [])
  assert.equal(v.ok, true)
  assert.equal(v.supportRatio, 1)
})

test('完全悬空判 unsupported', () => {
  const v = checkPose(cargo({ cargo_id: 'A', z: 900 }), [], BOX)
  assert.equal(v.unsupported, true)
  assert.equal(v.ok, false)
  assert.match(v.message, /悬空/)
})

test('只压住一半底面：比例 0.5，仍算通过（几何上放得住）', () => {
  const support = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 500, width_mm: 1000, height_mm: 900 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 900, length_mm: 1000, width_mm: 1000, height_mm: 800 })
  const v = checkPose(self, [support], BOX)
  assert.equal(v.supportRatio, 0.5)
  assert.equal(v.unsupported, false)
  // 几何能放 ≠ 承重合格：这一层不做 25kg 分摊，交给服务端。
  assert.equal(v.ok, true)
})

test('两块支撑有重叠时，支撑比例不重复计', () => {
  const b1 = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 800, width_mm: 1000, height_mm: 900 })
  const b2 = cargo({ cargo_id: 'C', x: 400, y: 0, z: 0, length_mm: 800, width_mm: 1000, height_mm: 900 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 900, length_mm: 1000, width_mm: 1000, height_mm: 800 })
  const v = checkPose(self, [b1, b2], BOX)
  // b1 覆盖 0..800，b2 覆盖 400..1200（截到 1000）→ 并集 0..1000 = 100%
  assert.equal(v.supportRatio, 1)
})

test('越界与重叠可以同时报，不在第一个错处停下', () => {
  const other = cargo({ cargo_id: 'B', x: 4900, y: 0, z: 0 })
  const v = checkPose(cargo({ cargo_id: 'A', x: 5000, y: 0, z: 0 }), [other], BOX)
  assert.equal(v.ok, false)
  assert.deepEqual(v.outOfBounds, ['x'])
  // 两者都已出柜，但几何上它们确实占了同一块空间——两个结论都要给出来，
  // 界面才能一次说清"既越界又压着别人"，而不是让用户改一次发现一个错。
  assert.deepEqual(v.overlaps, ['B'])
  assert.match(v.message, /超出柜内X方向/)
  assert.match(v.message, /B/)
})

// ---------------------------------------------------------------- 重力下落
// 下落只做一件事：在给定 x/y 上，给出"这只箱子最低能站住"的 z。它不判承重、
// 不判客户规则，也不写数据；松手后仍由服务端裁定。

test('空柜：从半空落下，落点是柜底 0', () => {
  const self = cargo({ cargo_id: 'A', x: 100, y: 100, z: 1500 })
  assert.equal(dropZ(self, [], BOX), 0)
})

test('正下方有箱子：落在它的顶面上', () => {
  const below = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, height_mm: 900 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 1500 })
  assert.equal(dropZ(self, [below], BOX), 900)
})

test('两层箱：落到最高那层的顶面', () => {
  const b1 = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, height_mm: 900 })
  const b2 = cargo({ cargo_id: 'C', x: 0, y: 0, z: 900, height_mm: 700 })
  // 自身 700 高：落到 1600 后 1600+700=2300 ≤ 2350，站得住。
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 2000, height_mm: 700 })
  assert.equal(dropZ(self, [b1, b2], BOX), 1600)
})

test('顶面没托住底面：不算落点，直接落到柜底', () => {
  // 支撑箱只占 y 0..400，自身在 y 600..1600：落上去底面完全悬空，几何站不住。
  const below = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 400, height_mm: 800 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 600, z: 1500, length_mm: 1000, width_mm: 1000 })
  const z = dropZ(self, [below], BOX)
  assert.equal(z, 0)
})

test('落点被占：跳过这一层，落在更下面', () => {
  const tall = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, height_mm: 1800 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 2200, height_mm: 500 })
  assert.equal(dropZ(self, [tall], BOX), 1800)
})

test('下落只降不升：柜底被占时保持原位，不会把箱子抬到别人顶上', () => {
  const below = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 5850, width_mm: 2350, height_mm: 900 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 200, height_mm: 300 })
  // 顶面 900 比当前位置高，下落不允许"往上跳"，只能留在 200。
  assert.equal(dropZ(self, [below], BOX), 200)
})

test('落点判定读取的是占位尺寸（与渲染、Validator 同源）', () => {
  const below = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 400, height_mm: 600 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 1200, length_mm: 1000, width_mm: 1000 })
  // 自身 1000 宽压在 400 宽的支撑上，几何上仍站得住（有接触）。
  assert.equal(dropZ(self, [below], BOX), 600)
})

test('同一位置已有自身：不会把自己当支撑', () => {
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 1500 })
  assert.equal(dropZ(self, [self], BOX), 0)
})

test('柜底被完全占住、又无处可落：返回原位而不是挪到非法位置', () => {
  const block = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 5850, width_mm: 2350, height_mm: 900 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 500 })
  // 顶面 900 比当前位置高，不能往上；柜底被占，只能保持原位。
  assert.equal(dropZ(self, [block], BOX), 500)
})

test('高度超出柜内净高的位置不会被选中', () => {
  // 支撑箱在 2000 处，自身 500 高：落在 2200 上会 2700 > 2350 越界，
  // 所以只能落到柜底。
  const tall = cargo({ cargo_id: 'B', x: 2000, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 2200 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 2350, height_mm: 500 })
  assert.equal(dropZ(self, [tall], BOX), 0)
})

test('落点一定是整数毫米', () => {
  const below = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, height_mm: 899.6 })
  const self = cargo({ cargo_id: 'A', x: 0, y: 0, z: 1500 })
  const z = dropZ(self, [below], BOX)
  assert.equal(Number.isInteger(z), true, `z=${z}`)
})

test('多箱并排：落到接触到的最高顶面（哪怕只压住一角）', () => {
  const b1 = cargo({ cargo_id: 'B', x: 0, y: 0, z: 0, length_mm: 1000, height_mm: 900 })
  const b2 = cargo({ cargo_id: 'C', x: 1000, y: 0, z: 0, length_mm: 1000, height_mm: 600 })
  const self = cargo({ cargo_id: 'A', x: 900, y: 0, z: 1500, height_mm: 500 })
  // 900 这一层：与 b1(0..900) 刚好共面不重叠，与 b2(0..600) 无交；底面压住
  // b1 顶面 100mm 宽，几何上站得住，所以落 900 而不是 600。
  // 注意：几何站得住 ≠ 承重合格，25kg 分摊由服务端判。
  assert.equal(dropZ(self, [b1, b2], BOX), 900)
})
