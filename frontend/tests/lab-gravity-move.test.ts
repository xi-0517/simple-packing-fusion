/**
 * 柜内"移动"引发的级联（不是抽出）。
 *
 * 为什么单独一个文件：`labGravity.test.ts` 锁的是"抽出后落体"这套纯函数本身；
 * 这里锁的是**移动场景的调用口径**——用"移动前的几何"当 `removed`、用"移动后
 * 的布局"当 `placements`。这个组合一旦写反（比如拿新位置当 removed），受影响
 * 区域就恒为空，级联静默地什么都不做，界面上表现为"下方货被拖走，上方的悬空，
 * 要点一下才掉"。这种 bug 不会报错，只会让用户觉得软件卡了。
 */

import test from 'node:test'
import assert from 'node:assert/strict'

import { applyCascade, cascadeAfterRemoval } from '../src/components/loading3d/lab/labGravity.ts'

const GP20 = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const box = (
  id: string, x: number, y: number, z: number,
  length_mm = 1200, width_mm = 1000, height_mm = 800,
) => ({ id, x, y, z, length_mm, width_mm, height_mm })

test('柜内移动：原先压在被移动货物顶面上的货，自动落到柜底', () => {
  const aBefore = box('A', 0, 0, 0)
  const b = box('B', 0, 0, 800, 1200, 1000, 600)
  // A 从 (0,0) 搬到 (3000,0)：B 留在原地，脚下已经没有东西
  const after = [box('A', 3000, 0, 0), b]

  const r = cascadeAfterRemoval(after, GP20, { need: 1, removed: aBefore })
  assert.deepEqual(r.region, ['B'], '受影响区域必须只含原先压在 A 顶面的 B')
  assert.equal(r.moves.length, 1)
  assert.equal(r.moves[0].id, 'B')
  assert.equal(r.moves[0].fromZ, 800)
  assert.equal(r.moves[0].toZ, 0, 'B 必须落到柜底')
  assert.equal(r.moves[0].status, 'SETTLED')
  assert.equal(r.collisions.length, 0)

  const merged = applyCascade(after, r)
  assert.equal(merged.find((p) => p.id === 'B')!.z, 0)
  assert.equal(merged.find((p) => p.id === 'A')!.z, 0, 'A 自己的高度不能被级联改')
})

test('柜内移动：把上面那件搬走，下面那件不动', () => {
  const a = box('A', 0, 0, 0)
  const bBefore = box('B', 0, 0, 800, 1200, 1000, 600)
  // B 被搬走，A 留在原地
  const after = [a, box('B', 3000, 0, 0, 1200, 1000, 600)]

  const r = cascadeAfterRemoval(after, GP20, { need: 1, removed: bBefore })
  assert.deepEqual(r.region, [], 'B 顶上没有货，受影响区域必须为空')
  assert.equal(r.moves.length, 0)
  assert.equal(r.unresolved.length, 0)
})

test('柜内移动：三层堆叠，抽走中间那层时上面两层依次落到柜底', () => {
  const midBefore = box('M', 0, 0, 800, 1200, 1000, 600)
  const after = [
    box('BOT', 0, 0, 0, 1200, 1000, 800),
    box('M', 3000, 0, 0, 1200, 1000, 600), // 搬走了
    box('TOP', 0, 0, 1400, 1200, 1000, 500), // 原先压在 M 上
  ]

  const r = cascadeAfterRemoval(after, GP20, { need: 1, removed: midBefore })
  assert.deepEqual(r.region, ['TOP'])
  const merged = applyCascade(after, r)
  const top = merged.find((p) => p.id === 'TOP')!
  assert.equal(top.z, 800, 'TOP 必须落到 BOT 的顶面（800），不是柜底')
  assert.equal(r.moves[0].status, 'SETTLED')
  assert.deepEqual(r.moves[0].supportIds, ['BOT'])
})

test('柜内移动：搬到新位置的货仍然能托住别人', () => {
  const aBefore = box('A', 0, 0, 0)
  // A 搬到 (0,0) 正下方不动，但 C 压在 A 的新位置上
  const after = [
    box('A', 0, 0, 0),
    box('C', 0, 0, 800, 1200, 1000, 600),
  ]
  const r = cascadeAfterRemoval(after, GP20, { need: 1, removed: aBefore })
  // A 的"移动前几何"与 C 的支撑关系一致，C 仍被完全托住 → 不该动
  assert.equal(r.moves.length, 0, 'C 的支撑没有变化，级联不得无端移动它')
  assert.deepEqual(r.region, ['C'], '区域仍应包含 C（它压在 A 顶面上）')
})
