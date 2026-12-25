/**
 * 标签屏幕空间避让 · 纯函数测试
 *
 * 验收标准不是"看起来不重叠"，而是：同一批输入每次排出同样的结果（可复现）、
 * 高优先级一定先占位、挪不动的标签明确报 hidden 而不是静默消失。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  LABEL_GAP_PX, layoutLabels, summarizeLayout, type LabelAnchorInput,
} from '../src/components/loading3d/labelLayout.ts'

const vp = { w: 800, h: 600 }

function label(id: string, ax: number, ay: number, priority = 100,
  w = 60, h = 20): LabelAnchorInput {
  return { id, ax, ay, w, h, priority }
}

test('互不重叠时全部保持原位，零位移', () => {
  const slots = layoutLabels([
    label('A', 100, 100),
    label('B', 300, 100),
    label('C', 500, 300),
  ], { viewport: vp })
  assert.equal(slots.length, 3)
  for (const s of slots) {
    assert.equal(s.level, 'anchor')
    assert.equal(s.dx, 0)
    assert.equal(s.dy, 0)
  }
})

test('两张完全重合：高优先级留原位，低优先级挪走', () => {
  const slots = layoutLabels([
    label('LOW', 200, 200, 10),
    label('HIGH', 200, 200, 900),
  ], { viewport: vp })
  const high = slots.find((s) => s.id === 'HIGH')!
  const low = slots.find((s) => s.id === 'LOW')!
  assert.equal(high.level, 'anchor')
  assert.equal(low.level, 'shifted')
  assert.ok(Math.abs(low.dy) > 0 || Math.abs(low.dx) > 0)
})

test('优先级决定谁让路：交换优先级，结果互换', () => {
  const a = layoutLabels([
    label('A', 200, 200, 900), label('B', 200, 200, 10),
  ], { viewport: vp })
  const b = layoutLabels([
    label('A', 200, 200, 10), label('B', 200, 200, 900),
  ], { viewport: vp })
  assert.equal(a.find((s) => s.id === 'A')!.level, 'anchor')
  assert.equal(b.find((s) => s.id === 'B')!.level, 'anchor')
})

test('同级冲突按 id 稳定：输入顺序不同，结果相同', () => {
  const forward = layoutLabels([label('A', 200, 200), label('B', 200, 200)], { viewport: vp })
  const backward = layoutLabels([label('B', 200, 200), label('A', 200, 200)], { viewport: vp })
  const pick = (xs: typeof forward, id: string) => {
    const s = xs.find((x) => x.id === id)!
    return `${s.level}:${s.dx}:${s.dy}`
  }
  assert.equal(pick(forward, 'A'), pick(backward, 'A'))
  assert.equal(pick(forward, 'B'), pick(backward, 'B'))
})

test('挪不动的标签报 hidden/OCCLUDED，而不是静默消失', () => {
  // 同一位置堆 40 张：候选位只有 1 + 8*steps 个，必然有放不下的。
  const many = Array.from({ length: 40 }, (_, i) => label(`X${i}`, 400, 300, 100))
  const slots = layoutLabels(many, { viewport: vp, steps: 1 })
  const hidden = slots.filter((s) => s.level === 'hidden')
  assert.ok(hidden.length > 0, '必然有标签放不下')
  assert.ok(hidden.every((s) => s.reason === 'OCCLUDED'))
  const summary = summarizeLayout(slots)
  assert.equal(summary.total, 40)
  assert.equal(summary.hidden, hidden.length)
  assert.equal(summary.anchor + summary.shifted + summary.hidden, 40, '三种状态必须覆盖全部')
})

test('锚点在视口外记 OFFSCREEN，且不挤占柜内标签的位置', () => {
  const slots = layoutLabels([
    label('OUT', -500, 300, 9999),
    label('IN', 400, 300, 10),
  ], { viewport: vp })
  assert.equal(slots.find((s) => s.id === 'OUT')!.level, 'hidden')
  assert.equal(slots.find((s) => s.id === 'OUT')!.reason, 'OFFSCREEN')
  // 视口外那张不能把视口内这张挤走。
  assert.equal(slots.find((s) => s.id === 'IN')!.level, 'anchor')
})

test('位移受 steps 限制，不会飞离货物', () => {
  const h = 20, gap = LABEL_GAP_PX, steps = 2
  const many = Array.from({ length: 12 }, (_, i) => label(`Y${i}`, 400, 300, 100))
  const slots = layoutLabels(many, { viewport: vp, steps })
  const maxY = (h + gap) * steps
  for (const s of slots) {
    if (s.level === 'hidden') continue
    assert.ok(Math.abs(s.dy) <= maxY + 0.001, `${s.id} 纵向位移 ${s.dy} 超限`)
  }
})

test('粘性：上次位置仍可用时沿用，不重新挪', () => {
  const sticky = new Map([['B', { dx: 0, dy: 22 }]])
  const slots = layoutLabels([
    label('A', 200, 200, 900),
    label('B', 200, 200, 10),
  ], { viewport: vp, sticky })
  const b = slots.find((s) => s.id === 'B')!
  assert.equal(b.level, 'shifted')
  assert.equal(b.dy, 22, '应当沿用上次的偏移，而不是重新算一个')
})

test('粘性位置若已不可用（超范围）则忽略，回到正常候选', () => {
  const sticky = new Map([['B', { dx: 0, dy: 9999 }]])
  const slots = layoutLabels([
    label('A', 200, 200, 900),
    label('B', 200, 200, 10),
  ], { viewport: vp, sticky, steps: 1 })
  const b = slots.find((s) => s.id === 'B')!
  assert.ok(Math.abs(b.dy) <= (20 + LABEL_GAP_PX) * 1 + 0.001)
})

test('结果不出视口（能挪的都挪进来）', () => {
  const slots = layoutLabels([
    label('EDGE', 10, 300, 900, 80, 20),
  ], { viewport: vp })
  const s = slots[0]
  assert.ok(s.x >= 0 || s.x + 80 <= vp.w)
})

test('180 件压力：结果自洽且耗时可接受', () => {
  const many: LabelAnchorInput[] = []
  for (let i = 0; i < 180; i += 1) {
    many.push(label(`P${i}`, 40 + (i % 15) * 50, 60 + Math.floor(i / 15) * 40, 100 + (i % 3)))
  }
  const t0 = performance.now()
  const slots = layoutLabels(many, { viewport: { w: 1200, h: 900 } })
  const ms = performance.now() - t0
  assert.equal(slots.length, 180)
  const summary = summarizeLayout(slots)
  assert.equal(summary.total, 180)
  assert.equal(summary.anchor + summary.shifted + summary.hidden, 180)
  assert.ok(ms < 80, `180 件排布耗时 ${ms.toFixed(1)}ms，超过 80ms 预算`)
})

test('空输入返回空数组，不抛异常', () => {
  assert.deepEqual(layoutLabels([], { viewport: vp }), [])
  assert.deepEqual(summarizeLayout([]), { total: 0, anchor: 0, shifted: 0, hidden: 0, occluded: 0 })
})
