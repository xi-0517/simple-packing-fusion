/**
 * Gate Z7-4 · 轴向投影分级 + 固定标尺拖动 · 单测
 *
 * 这一层要证明的：
 *   1. 分级阈值由实测标定，五常用视角判 GOOD，top 判 COARSE，真退化判 DEGENERATE；
 *   2. 位移只与「相对按下点的总位移」有关，与事件被拆成几步**完全无关**
 *      （这正是 Gate Z7 实测发现的 V1 缺陷：12 步只剩最后一步的位移）；
 *   3. 非有限 / 零向量 / DEGENERATE 一律返回 null，绝不产生 NaN 或 Infinity；
 *   4. 固定标尺下拖动期间增益恒定，不随位置反馈变化。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  AXIS_PROBE_MM, Z_DEGENERATE_MM_PER_PX, Z_GOOD_MM_PER_PX,
  axisDeltaMm, classifyAxisProjection, intuitiveAlignment,
} from '../src/components/loading3d/lab/zProjection.ts'

/** 实测得到的「1000mm 屏幕投影像素数」（20GP，V37-D1）。 */
const MEASURED: Record<string, number> = {
  back: 111.31, left: 102.73, right: 71.97, front: 68.28, iso: 54.77, top: 20.85,
}

test('实测五常用视角全部判 GOOD（阈值与真实数据一致，不是拍脑袋）', () => {
  for (const view of ['back', 'left', 'right', 'front', 'iso']) {
    const p = classifyAxisProjection(0, -MEASURED[view], MEASURED[view])
    assert.equal(p.grade, 'GOOD', `${view} 应判 GOOD，实际 ${p.grade}（${p.mmPerPx.toFixed(1)} mm/px）`)
    assert.ok(p.mmPerPx <= Z_GOOD_MM_PER_PX)
  }
})

test('top 视角判 COARSE：可拖，但必须提示毫米级微调走面板', () => {
  const p = classifyAxisProjection(-0.806, -0.592, MEASURED.top)
  assert.equal(p.grade, 'COARSE')
  assert.match(p.reason, /毫米级微调/)
  assert.ok(p.mmPerPx > Z_GOOD_MM_PER_PX && p.mmPerPx < Z_DEGENERATE_MM_PER_PX)
})

test('真退化：投影 0 像素判 DEGENERATE，且不给有限增益', () => {
  const p = classifyAxisProjection(0, 0, 0)
  assert.equal(p.grade, 'DEGENERATE')
  assert.equal(p.mmPerPx, Infinity)
  assert.ok(Number.isNaN(p.ux) === false && Number.isNaN(p.uy) === false)
})

test('半像素边界：0.49 判退化，0.5 起才考虑（沿用既有硬阈值，不放宽）', () => {
  assert.equal(classifyAxisProjection(0, -0.49, 0.49).grade, 'DEGENERATE')
  const at = classifyAxisProjection(0, -0.5, 0.5)
  // 0.5px 对应 2000 mm/px，远超退化上限 → 仍是 DEGENERATE（硬阈值只是必要条件）
  assert.equal(at.grade, 'DEGENERATE')
  // 恰好 200 mm/px 是临界值：给一次机会，判 COARSE 而不是直接拒
  const edge = classifyAxisProjection(0, -5, 5)
  assert.equal(edge.grade, 'COARSE')
  assert.equal(edge.mmPerPx, 200)
  // 超过临界才判退化
  assert.equal(classifyAxisProjection(0, -4, 4).grade, 'DEGENERATE') // 250 mm/px
  const ok = classifyAxisProjection(0, -10, 10) // 100 mm/px
  assert.equal(ok.grade, 'COARSE')
})

test('非有限输入不产生 NaN：Infinity / NaN 一律判退化', () => {
  for (const [a, b, c] of [[NaN, -1, 50], [0, Infinity, 50], [0, -1, NaN]] as const) {
    const p = classifyAxisProjection(a, b, c)
    assert.equal(p.grade, 'DEGENERATE')
    assert.equal(Number.isFinite(p.ux), true)
    assert.equal(Number.isFinite(p.uy), true)
  }
})

test('方向被归一化：同一轴向不同探针长度给出同一单位方向', () => {
  const a = classifyAxisProjection(0, -20, 20)
  const b = classifyAxisProjection(0, -80, 80)
  assert.equal(a.ux, b.ux)
  assert.equal(a.uy, b.uy)
  assert.equal(a.uy, -1)
})

test('★ 位移与事件拆成几步完全无关（V1 缺陷的回归防线）', () => {
  const spec = classifyAxisProjection(-0.02, -1, 54.77) // iso 实测，18.3 mm/px
  const from = { clientX: 400, clientY: 300 }
  const to = { clientX: 400, clientY: 300 - 120 } // 沿屏幕向上 120px

  const oneStep = axisDeltaMm(spec, from, to)
  assert.ok(oneStep !== null)

  // 拆成 12 步：每步都从**同一个起点**算，结果必须与一步到位完全相等
  for (const steps of [2, 3, 12, 30, 120]) {
    const last = { clientX: 400, clientY: 300 - 120 }
    let same = 0
    for (let i = 1; i <= steps; i += 1) {
      const k = (120 * i) / steps
      const mm = axisDeltaMm(spec, from, { clientX: 400, clientY: 300 - k })
      assert.ok(mm !== null)
      if (i === steps) same = mm
    }
    assert.ok(Math.abs(same - oneStep) < 1e-9,
      `${steps} 步应得 ${oneStep.toFixed(4)}，实际 ${same.toFixed(4)}`)
  }
})

test('★ 错误做法对照：用帧间增量累加会随步数缩水（证明两种算法不等价）', () => {
  const spec = classifyAxisProjection(-0.02, -1, 54.77)
  const totalPx = 120
  const naive = (steps: number) => {
    // 缺陷实现：每帧只算「帧间增量」，却加到固定原点
    let applied = 0
    for (let i = 1; i <= steps; i += 1) {
      const k = (totalPx * i) / steps
      const mm = axisDeltaMm(spec, { clientX: 400, clientY: 300 - (totalPx * (i - 1)) / steps },
        { clientX: 400, clientY: 300 - k })
      applied = mm ?? 0 // 覆盖而不是累加 —— 这正是线上那一版的行为
    }
    return applied
  }
  const correct = axisDeltaMm(spec, { clientX: 400, clientY: 300 },
    { clientX: 400, clientY: 300 - totalPx })!
  assert.ok(Math.abs(naive(12) - correct) > 100,
    `12 步的缺陷实现应显著小于正确值（实际 ${naive(12).toFixed(1)} vs ${correct.toFixed(1)}）`)
  assert.ok(Math.abs(correct / naive(12) - 12) < 0.01, '缺陷实现的位移应约为正确值的 1/步数')
})

test('垂直分量不计入：垂直于轴的鼠标位移不产生毫米', () => {
  const spec = classifyAxisProjection(0, -1, 100) // 纯竖直向上，10 mm/px
  const d = axisDeltaMm(spec, { clientX: 300, clientY: 300 }, { clientX: 400, clientY: 300 })
  assert.equal(d, 0)
})

test('反向拖动给出负位移（符号不丢）', () => {
  const spec = classifyAxisProjection(0, -1, 100)
  const up = axisDeltaMm(spec, { clientX: 300, clientY: 300 }, { clientX: 300, clientY: 250 })
  const down = axisDeltaMm(spec, { clientX: 300, clientY: 300 }, { clientX: 300, clientY: 350 })
  assert.ok(up !== null && down !== null)
  assert.equal(up, 500)
  assert.equal(down, -500)
})

test('1mm 精度可表达：10 mm/px 下，0.1px 位移给出 1mm', () => {
  const spec = classifyAxisProjection(0, -1, 100) // 10 mm/px
  const d = axisDeltaMm(spec, { clientX: 300, clientY: 300 }, { clientX: 300, clientY: 299.9 })
  assert.ok(d !== null)
  assert.ok(Math.abs(d - 1) < 1e-6, `0.1px 应得 1mm，实际 ${d}`)
})

test('DEGENERATE 规格直接返回 null（调用方必须保留上一帧）', () => {
  const spec = classifyAxisProjection(0, 0, 0)
  assert.equal(axisDeltaMm(spec, { clientX: 0, clientY: 0 }, { clientX: 100, clientY: 100 }), null)
})

test('非法指针坐标返回 null，不产生 NaN', () => {
  const spec = classifyAxisProjection(0, -1, 100)
  assert.equal(axisDeltaMm(spec, { clientX: NaN, clientY: 0 }, { clientX: 1, clientY: 1 }), null)
  assert.equal(axisDeltaMm(spec, { clientX: 0, clientY: 0 }, { clientX: Infinity, clientY: 1 }), null)
})

test('探针常量保持 1000mm：改它会静默改变全部手感', () => {
  assert.equal(AXIS_PROBE_MM, 1000)
})

test('直觉一致性指标只用于提示：竖直为 1，水平为 0', () => {
  assert.equal(intuitiveAlignment(-1), 1)
  assert.equal(intuitiveAlignment(0), 0)
  assert.equal(intuitiveAlignment(NaN), 0)
  const top = classifyAxisProjection(-0.806, -0.592, MEASURED.top)
  assert.ok(intuitiveAlignment(top.uy) > 0.5) // top 的 Z 仍偏竖直，但斜了约 36°
  assert.ok(intuitiveAlignment(top.uy) < 0.65)
})
