/**
 * P3.1 · 调整方式收敛：只保留「屏幕」Gizmo 调整。
 *
 * 产品指令：只保留屏幕调整，其余调整方式收敛。断言：
 *   1. 界面可选 Gizmo 模式只有 screen（UI_GIZMO_MODES），
 *   2. 历史模式（x/y/z/xyz/xy/xz/yz）或外部误传都归一为 screen，
 *   3. null/关闭保持关闭，numeric/smart 不是 Gizmo 调整模式 → null，
 *   4. 面板与壳层不再默认进入 xyz，而是 screen。
 */
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  SCREEN_MODE, UI_GIZMO_MODES, normalizeGizmoMode,
} from '../src/components/loading3d/lab/manipulationModes.ts'

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(resolve(here, '..', rel), 'utf-8')
const count = (s: string, needle: string) => s.split(needle).length - 1

test('P31-M1 界面 Gizmo 模式只有屏幕一种', () => {
  assert.equal(SCREEN_MODE, 'screen')
  assert.deepEqual([...UI_GIZMO_MODES], ['screen'])
})

test('P31-M2 任意历史模式归一为 screen，null 保持关闭', () => {
  for (const legacy of ['x', 'y', 'z', 'xyz', 'xy', 'xz', 'yz'] as const) {
    assert.equal(normalizeGizmoMode(legacy), 'screen', `${legacy} 应收敛为 screen`)
  }
  assert.equal(normalizeGizmoMode('screen'), 'screen')
  assert.equal(normalizeGizmoMode(null), null)
  assert.equal(normalizeGizmoMode(undefined), null)
  // numeric / smart 是面板输入/路径规划模式，不是 Gizmo 调整模式
  assert.equal(normalizeGizmoMode('numeric'), null)
  assert.equal(normalizeGizmoMode('smart'), null)
})

test('P31-M3 面板 Segmented 只暴露 关 / 屏幕，且不再默认设 xyz', () => {
  const panel = read('src/components/loading3d/lab/PhysicsLabPanel.tsx')
  assert.equal(count(panel, "{ label: '屏幕', value: 'screen' }"), 1)
  for (const gone of ["{ label: 'XYZ', value: 'xyz' }", "{ label: 'XY', value: 'xy' }", "{ label: 'XZ', value: 'xz' }", "{ label: 'YZ', value: 'yz' }"]) {
    assert.equal(panel.includes(gone), false, `不应再暴露 ${gone}`)
  }
  assert.equal(panel.includes("setManipMode('xyz')"), false, '不应再默认设置 xyz 模式')
  assert.match(panel, /setManipMode\(SCREEN_MODE\)/)
  // 引擎调用前已归一为 screen | null，不再把历史轴向模式传入 SceneEngine
  assert.match(panel, /engine\.setManipGizmo\(target \? toRenderable\(target\) : null, target \? manipMode : null\)/)
})

test('P31-M4 主工作台默认进入屏幕调整而非关闭', () => {
  const page = read('src/pages/SimplePacking.tsx')
  assert.match(page, /useState<ManipulationMode \| null>\('screen'\)/)
})
