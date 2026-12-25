/**
 * V4.1 统一三维工作台结构守卫。
 *
 * 页面只允许存在唯一一个正式三维场景挂载点：
 *   SimplePacking → UnifiedWorkbench → SharedWorkbenchOverlay(embedded) → PhysicsLabPanel(embedded)
 * 业务面板（FullLoadPanel / ManualLoadingPanel）不得再自行渲染第二套 3D 工作台，
 * 也不得再在面板内整屏弹出第二份 PhysicsLabPanel。
 *
 * 这里用源码结构断言（无 DOM 依赖），锁定唯一场景与规则中心的关键接线，
 * 防止回归时出现“两个三维场景 / 两套货物池 / 旧 JSON 规则页”。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(resolve(here, '..', rel), 'utf-8')
const count = (s: string, needle: string) => s.split(needle).length - 1

test('SimplePacking 只通过 UnifiedWorkbench 挂载唯一三维场景', () => {
  const s = read('src/pages/SimplePacking.tsx')
  assert.equal(/import\s+LoadingWorkbench3D/.test(s), false)
  assert.equal(/import\s+SharedWorkbenchOverlay/.test(s), false)
  assert.match(s, /import UnifiedWorkbench from '\.\.\/components\/workstation\/UnifiedWorkbench'/)
  assert.equal(count(s, '<UnifiedWorkbench'), 1)
  assert.equal(count(s, '<LoadingWorkbench3D'), 0)
  assert.equal(count(s, '<SharedWorkbenchOverlay'), 0)
  // V5.6.1：外壳升级为 ConfigurableWorkbench，但唯一三维场景仍只由 UnifiedWorkbench 注入
  assert.match(s, /import ConfigurableWorkbench from '\.\.\/components\/workstation\/v561\/ConfigurableWorkbench'/)
  assert.match(s, /renderEngine=\{\(\) =>/)
})

test('UnifiedWorkbench 唯一挂载 SharedWorkbenchOverlay 并采用 embedded 模式', () => {
  const s = read('src/components/workstation/UnifiedWorkbench.tsx')
  assert.equal(count(s, '<SharedWorkbenchOverlay'), 1)
  assert.match(s, /embedded/)
  assert.match(s, /dockExtra=/)
  assert.match(s, /inspectorExtra=/)
  assert.match(s, /data-testid="unified-workbench"/)
  assert.match(s, /data-testid="unified-workbench-empty"/)
  assert.match(s, /交互草稿层/)
})

test('SharedWorkbenchOverlay 仍是唯一挂载 PhysicsLabPanel 的位置', () => {
  const s = read('src/components/workstation/SharedWorkbenchOverlay.tsx')
  assert.equal(/import PhysicsLabPanel/.test(s), true)
  assert.equal(count(s, '<PhysicsLabPanel'), 1)
  assert.match(s, /embedded/)
  assert.match(s, /data-testid="workstation-shared-lab"/)
  assert.match(s, /data-testid="workstation-container-tabs"/)
})

test('PhysicsLabPanel 支持嵌入式统一工作台且保留物理交互 testid', () => {
  const s = read('src/components/loading3d/lab/PhysicsLabPanel.tsx')
  assert.match(s, /embedded\?:\s*boolean/)
  assert.match(s, /dockExtra\?:\s*ReactNode/)
  assert.match(s, /inspectorExtra\?:\s*ReactNode/)
  assert.match(s, /lab-workstation--embedded/)
  assert.match(s, /data-testid="lab-dock-extra"/)
  assert.match(s, /data-testid="lab-inspector-extra"/)
  assert.match(s, /data-testid="lab-header-status"/)
})

test('FullLoadPanel / ManualLoadingPanel 不再渲染第二套 3D 工作台', () => {
  for (const rel of ['src/components/FullLoadPanel.tsx', 'src/components/manual/ManualLoadingPanel.tsx']) {
    const s = read(rel)
    assert.equal(count(s, '<LoadingWorkbench3D'), 0, `${rel} 不得渲染 LoadingWorkbench3D`)
    assert.equal(count(s, '<PhysicsLabPanel'), 0, `${rel} 不得渲染 PhysicsLabPanel`)
    assert.equal(/import\s+PhysicsLabPanel/.test(s), false, `${rel} 不得导入 PhysicsLabPanel`)
  }
  const full = read('src/components/FullLoadPanel.tsx')
  assert.match(full, /data-testid="full-load-unified-scene-notice"/)
  assert.match(full, /data-testid="full-load-open-unified-scene"/)
  const manual = read('src/components/manual/ManualLoadingPanel.tsx')
  assert.match(manual, /data-testid="manual-unified-scene-notice"/)
  assert.match(manual, /data-testid="manual-open-unified-scene"/)
})

test('V1WorkbenchShell 支持隐藏左侧货物栏并由统一工作台注入 Dock', () => {
  const s = read('src/components/workstation/V1WorkbenchShell.tsx')
  assert.match(s, /hideCargoRail\?:\s*boolean/)
  assert.match(s, /wb3--unified/)
  assert.match(s, /data-unified/)
  const css = read('src/design/ui-v1.css')
  assert.match(css, /wb3--unified/)
  assert.match(css, /wb3-unified/)
})

test('CustomerRulesPage 已切换为结构化规则中心，不再调用旧 JSON 规则接口', () => {
  const s = read('src/pages/CustomerRulesPage.tsx')
  assert.equal(s.includes('/loading/customer-profiles'), false)
  assert.match(s, /from '\.\.\/api\/ruleCenter'/)
  assert.match(s, /data-testid="rule-center-editor"/)
  assert.match(s, /data-testid="rule-set-enabled"/)
  assert.match(s, /data-testid="rule-save"/)
  assert.match(s, /data-testid="rule-capability-modal"/)
  assert.match(s, /statusPresentation/)
  // 规则测试可运行 3D Solver 并展示证据
  assert.match(s, /data-testid="rule-test-solver-run"/)
})

test('规则中心 API 客户端覆盖能力矩阵/版本/启停/测试', () => {
  const s = read('src/api/ruleCenter.ts')
  for (const endpoint of [
    '/rule-center/capabilities',
    '/rule-center/compile-preview',
    '/rule-center/rule-sets',
    '/enabled',
    '/test',
  ]) {
    assert.ok(s.includes(endpoint), `缺少 ${endpoint}`)
  }
})
