/**
 * 货物标签规划 · 纯函数测试
 *
 * 标签是"看得见"的东西，最容易写成"改了个 state 就算做了"。这里锁三件事：
 *   1. 每个标签真的绑在某个 CargoPackage id 上（不造假键、不漏件）；
 *   2. 四种模式产出的内容确实不同（不是只换了一个变量）；
 *   3. 件数变多时是"变短变密"，不是"整片消失"。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  LABEL_DENSE_COUNT, buriedCargoIds, planLabels, shortLabel,
  type LabelGeometry,
} from '../src/components/loading3d/cargoLabels.ts'

const items = [
  { id: 'JS-1', name: '木制包装箱' },
  { id: 'JS-2', name: '木制包装箱' },
  { id: 'ZY-21', name: '' },
  { id: 'NO-DASH', name: 'NO-DASH' },
]

test('全部货名：编号 + 货名两行；货名与编号相同的件不重复一行', () => {
  const plan = planLabels({ items, mode: 'all', selectedId: null })
  assert.equal(plan.length, 4)
  assert.deepEqual(plan[0].lines, ['JS-1', '木制包装箱'])
  assert.deepEqual(plan[2].lines, ['ZY-21'], '没有货名时只画编号，不画空行')
  assert.deepEqual(plan[3].lines, ['NO-DASH'], '货名等于编号时不重复')
})

test('简洁编号：只画末段，用于密集场景', () => {
  const plan = planLabels({ items, mode: 'short', selectedId: null })
  assert.deepEqual(plan.map((p) => p.lines[0]), ['1', '2', '21', 'DASH'])
  assert.ok(plan.every((p) => p.lines.length === 1))
})

test('仅选中：只画选中那一件（其余全部不画，但不是"关掉"）', () => {
  const plan = planLabels({ items, mode: 'selected', selectedId: 'JS-2' })
  assert.equal(plan.length, 1)
  assert.equal(plan[0].id, 'JS-2')
  assert.equal(planLabels({ items, mode: 'selected', selectedId: null }).length, 0)
})

test('关闭：一件都不画', () => {
  assert.deepEqual(planLabels({ items, mode: 'off', selectedId: 'JS-1' }), [])
})

test('密集：超过阈值自动单行 + 货名截断，而不是整体隐藏', () => {
  const many = Array.from({ length: LABEL_DENSE_COUNT + 1 }, (_, i) => ({
    id: `PKG-${i}`, name: '很长的货物名称需要截断处理',
  }))
  const plan = planLabels({ items: many, mode: 'all' })
  assert.equal(plan.length, many.length, '密集时标签数量不能减少')
  assert.ok(plan.every((p) => p.dense), '必须标记为密集排版')
  assert.ok(plan[0].lines[1].length <= 6, `货名应截断到 6 字内：${plan[0].lines[1]}`)
  assert.ok(plan[0].lines[1].endsWith('…'))
})

test('稀疏：件数未超阈值时按正常字号，不截断到 6 字', () => {
  const plan = planLabels({ items: items.slice(0, 2), mode: 'all', dense: false })
  assert.ok(plan.every((p) => !p.dense))
  assert.deepEqual(plan[0].lines, ['JS-1', '木制包装箱'])
})

test('每个标签都绑定到真实 CargoPackage id（不新增、不改写）', () => {
  const ids = new Set(items.map((i) => i.id))
  const plan = planLabels({ items, mode: 'all' })
  for (const p of plan) assert.ok(ids.has(p.id), `标签 ${p.id} 不在包装清单里`)
  assert.equal(new Set(plan.map((p) => p.id)).size, plan.length, '同一件货不得出现两个标签')
})

test('超长文本截断，标签不会被拉成一条横线', () => {
  const plan = planLabels({
    items: [{ id: 'VERY-LONG-PACKAGE-ID-0001', name: '超长货物名称超长货物名称超长货物名称' }],
    mode: 'all',
  })
  assert.ok(plan[0].lines[0].length <= 14)
  assert.ok(plan[0].lines[1].length <= 10)
})

test('shortLabel：有分隔符取末段，无分隔符保留原值', () => {
  assert.equal(shortLabel('JS-2'), '2')
  assert.equal(shortLabel('POOL-A1-1'), '1')
  assert.equal(shortLabel('DLLS'), 'DLLS')
})

// ---------------------------------------------------------------------------
// 挤压场景：遮挡抑制 + 规模基准（20 / 80 / 180 件）
// ---------------------------------------------------------------------------

const geo = (id: string, over: Partial<LabelGeometry> = {}): LabelGeometry => ({
  id, x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 700, ...over,
})

test('遮挡抑制：被同尺寸货物完全压住的件不画标签（避免浮在别人表面）', () => {
  const items = [
    geo('A'), geo('B', { z: 700 }), geo('C', { z: 1400 }),
  ]
  const buried = buriedCargoIds(items)
  assert.deepEqual([...buried].sort(), ['A', 'B'], 'A、B 被压住，C 是顶层')
})

test('遮挡抑制：只压住 60% 不算"完全埋住"，仍要显示标签', () => {
  const items = [
    geo('A'),
    geo('B', { z: 700, x: 400 }),
  ]
  assert.equal(buriedCargoIds(items).size, 0)
})

test('遮挡抑制：并排的货互不影响', () => {
  const items = [geo('A'), geo('B', { x: 1200 })]
  assert.equal(buriedCargoIds(items).size, 0)
})

/** 造 n 件货：每层 10 件（5 列 × 2 排）向上堆叠，用于规模基准。 */
function bulk(n: number): LabelGeometry[] {
  const out: LabelGeometry[] = []
  for (let i = 0; i < n; i += 1) {
    const layer = Math.floor(i / 10)
    const k = i % 10
    out.push(geo(`PKG-${i}`, {
      x: (k % 5) * 1300,
      y: Math.floor(k / 5) * 1100,
      z: layer * 700,
    }))
  }
  return out
}

for (const n of [20, 80, 180]) {
  test(`规模 ${n} 件：标签规划齐全、遮挡判定可完成、耗时在预算内`, () => {
    const items = bulk(n)
    const t0 = performance.now()
    const plan = planLabels({ items: items.map((i) => ({ id: i.id, name: `货物 ${i.id}` })), mode: 'all' })
    const buried = buriedCargoIds(items)
    const ms = performance.now() - t0
    assert.equal(plan.length, n, '每件都要有标签规划（隐藏交给遮挡规则决定）')
    const shouldBeDense = n > LABEL_DENSE_COUNT
    assert.equal(plan.filter((p) => p.dense).length, shouldBeDense ? n : 0,
      `${n} 件的紧凑排版标记应与密度阈值一致`)
    assert.ok(plan.every((p) => p.lines.length === 2))
    assert.ok(buried.size > 0 && buried.size < n, `应有部分件被压住：${buried.size}/${n}`)
    // 纯规划不该成为负担：180 件也在 100 ms 以内（实测远小于此）。
    assert.ok(ms < 100, `规划 + 遮挡判定耗时 ${ms.toFixed(1)} ms 超出预算`)
  })
}
