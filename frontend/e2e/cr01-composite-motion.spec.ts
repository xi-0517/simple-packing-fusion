import { test, expect, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * CR-01 (Rule Center V2 + Composite Loading Unit) and P3-V (Motion Design
 * System) browser acceptance against the isolated running instance (:8012).
 *
 * Everything asserted here happens in a real Chromium page: login, navigation,
 * batch entry, 4×3 virtual group creation, Three.js hover / select / drag,
 * preview → commit with version + hash changes, recombination, rule-center
 * evaluation, expert-knowledge HARD rejection, reduced motion and an FPS
 * sample.  Motion invariants are read from the runtime probe
 * (`window.__spfMotion`) and the scene probe (`window.__compositeProbe`) so the
 * test fails if an animation ever rebuilds the SceneEngine, drops canonical
 * state or drifts coordinates.
 *
 * Credentials come from PW_USER / PW_PASSWORD; when absent the specs skip.
 */
const USER = process.env.PW_USER || ''
const PASSWORD = process.env.PW_PASSWORD || ''
const HERE = path.dirname(fileURLToPath(import.meta.url))
const EVIDENCE_DIR = path.resolve(HERE, '../../reports/evidence')

const DOMAIN_TAB_LABELS: Record<string, string> = {
  cargo_properties: '货物属性',
  stacking_load_bearing: '堆码与承载',
  weight_balance: '重量与重心',
  spatial_geometry: '空间与几何',
  loading_operations: '装卸作业',
  customer_expert_knowledge: '客户与经验知识',
}

type Vec3 = { x: number; y: number; z: number }

interface Snapshot {
  engineInitCount: number
  engineDisposeCount: number
  engineInitsByLabel: Record<string, number>
  engineAlive: Record<string, number>
  rebuildsDuringMotion: number
  tweenStarts: number
  tweenCompletions: number
  activeTweens: number
  tweensByKind: Record<string, number>
  interactions: Record<string, number>
  lastFeedback: string
  canonicalWrites: number
  stateLossEvents: number
  reducedMotion: boolean
  systemPrefersReducedMotion: boolean
  appReduceMotion: boolean
  effectiveSelectedDuration: number
  effectiveTweenDuration: number
  fpsSamples: Array<Record<string, unknown>>
  currentFps: Record<string, unknown> | null
}

interface MemberPositions {
  ids: string[]
  pos: Record<string, Vec3>
}

function ensureEvidenceDir(): void {
  fs.mkdirSync(EVIDENCE_DIR, { recursive: true })
}

async function writeEvidence(name: string, data: unknown): Promise<string> {
  ensureEvidenceDir()
  const file = path.join(EVIDENCE_DIR, name)
  fs.writeFileSync(file, JSON.stringify(data, null, 2), 'utf8')
  return file
}

async function login(page: Page): Promise<void> {
  await page.goto('/')
  await expect(page).toHaveTitle(/Simple Packing Fusion/)
  await page.locator('#username').click()
  await page.locator('#username').fill(USER)
  await page.locator('#password').click()
  await page.locator('#password').fill(PASSWORD)
  await page.getByRole('button', { name: /登\s*录/ }).click()
  await expect(page.getByText('简易智能装箱工作台')).toBeVisible({ timeout: 15_000 })
}

async function navTo(page: Page, label: string, pageTestId: string): Promise<void> {
  await page.getByRole('menuitem', { name: label }).click()
  await expect(page.getByTestId(pageTestId)).toBeVisible({ timeout: 15_000 })
}

async function probeSnapshot(page: Page): Promise<Snapshot> {
  const snap = await page.evaluate(() => {
    const w = window as unknown as { __spfMotion?: { snapshot: () => Record<string, unknown> } }
    return w.__spfMotion ? w.__spfMotion.snapshot() : null
  })
  expect(snap, 'window.__spfMotion probe missing').not.toBeNull()
  return snap as unknown as Snapshot
}

async function resetProbe(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as { __spfMotion?: { reset: () => void } }
    w.__spfMotion?.reset()
  })
}

async function memberPositions(page: Page): Promise<MemberPositions> {
  return page.evaluate(() => {
    const w = window as unknown as {
      __compositeProbe?: {
        memberIds: () => string[]
        meshPosition: (id: string) => { x: number; y: number; z: number; scale: number } | null
      }
    }
    const probe = w.__compositeProbe
    if (!probe) return { ids: [], pos: {} }
    const ids = probe.memberIds().slice().sort()
    const pos: Record<string, { x: number; y: number; z: number }> = {}
    for (const id of ids) {
      const p = probe.meshPosition(id)
      if (p) pos[id] = { x: p.x, y: p.y, z: p.z }
    }
    return { ids, pos }
  })
}

/** Uniform-translation check: every member moved by the same vector as the first one. */
function uniformShift(base: MemberPositions, next: MemberPositions): {
  count: number; maxDeviation: number; shift: Vec3; magnitude: number
} {
  const ids = base.ids.filter((id) => base.pos[id] && next.pos[id])
  if (ids.length < 2) return { count: ids.length, maxDeviation: Infinity, shift: { x: 0, y: 0, z: 0 }, magnitude: 0 }
  const first = ids[0]
  const shift = {
    x: next.pos[first].x - base.pos[first].x,
    y: next.pos[first].y - base.pos[first].y,
    z: next.pos[first].z - base.pos[first].z,
  }
  let maxDeviation = 0
  for (const id of ids) {
    const dx = next.pos[id].x - base.pos[id].x - shift.x
    const dy = next.pos[id].y - base.pos[id].y - shift.y
    const dz = next.pos[id].z - base.pos[id].z - shift.z
    maxDeviation = Math.max(maxDeviation, Math.abs(dx), Math.abs(dy), Math.abs(dz))
  }
  const magnitude = Math.sqrt(shift.x * shift.x + shift.y * shift.y + shift.z * shift.z)
  return { count: ids.length, maxDeviation, shift, magnitude }
}

/** Pairwise-distance preservation check (rigid rotation keeps all distances). */
function pairwiseDistanceDrift(base: MemberPositions, next: MemberPositions): number {
  const ids = base.ids.filter((id) => base.pos[id] && next.pos[id])
  let maxDrift = 0
  const pairs: Array<[number, number]> = [[0, 1], [0, Math.floor(ids.length / 2)], [1, ids.length - 1], [3, 7], [10, 25]]
  for (const [ia, ib] of pairs) {
    if (ia >= ids.length || ib >= ids.length) continue
    const a0 = base.pos[ids[ia]]
    const b0 = base.pos[ids[ib]]
    const a1 = next.pos[ids[ia]]
    const b1 = next.pos[ids[ib]]
    const d0 = Math.hypot(a0.x - b0.x, a0.y - b0.y, a0.z - b0.z)
    const d1 = Math.hypot(a1.x - b1.x, a1.y - b1.y, a1.z - b1.z)
    maxDrift = Math.max(maxDrift, Math.abs(d0 - d1))
  }
  return maxDrift
}

async function setNumber(page: Page, testId: string, value: number): Promise<void> {
  const loc = page.getByTestId(testId)
  const tag = await loc.evaluate((el) => el.tagName)
  const input = tag === 'INPUT' ? loc : loc.locator('input').first()
  await input.click()
  await input.fill(String(value))
  await input.blur()
}

async function pickVisibleMember(page: Page): Promise<{ id: string; x: number; y: number } | null> {
  return page.evaluate(() => {
    const w = window as unknown as {
      __compositeProbe?: {
        canvasRect: () => { x: number; y: number; width: number; height: number }
        memberIds: () => string[]
        memberScreenPos: (id: string) => { x: number; y: number } | null
      }
    }
    const probe = w.__compositeProbe
    if (!probe) return null
    const rect = probe.canvasRect()
    const cx = rect.x + rect.width / 2
    const cy = rect.y + rect.height / 2
    let best: { id: string; x: number; y: number } | null = null
    let bestD = Infinity
    for (const id of probe.memberIds()) {
      const p = probe.memberScreenPos(id)
      if (!p) continue
      if (p.x < rect.x + 16 || p.x > rect.x + rect.width - 16) continue
      if (p.y < rect.y + 16 || p.y > rect.y + rect.height - 16) continue
      const d = Math.hypot(p.x - cx, p.y - cy)
      if (d < bestD) {
        bestD = d
        best = { id, x: p.x, y: p.y }
      }
    }
    return best
  })
}

async function waitTweensSettled(page: Page, timeout = 2500): Promise<void> {
  await expect.poll(async () => (await probeSnapshot(page)).activeTweens, { timeout, intervals: [40, 80, 120] }).toBe(0)
}

async function clickOpAndWait(
  page: Page,
  testId: string,
  compositeId: string,
): Promise<{ status: number; body: Record<string, unknown> | null }> {
  const opPattern = `/composite/composites/${compositeId}/operations`
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.url().includes(opPattern) && r.request().method() === 'POST', { timeout: 20_000 }),
    page.getByTestId(testId).click(),
  ])
  let body: Record<string, unknown> | null = null
  try { body = (await resp.json()) as Record<string, unknown> } catch { body = null }
  expect(resp.status(), `POST ${opPattern} failed with ${resp.status()}`).toBeLessThan(300)
  return { status: resp.status(), body }
}

test.describe('CR-01 Composite Loading Unit + P3-V motion (real browser)', () => {
  test('batch entry → 4×3 group → 3D hover/select/drag → preview → commit → gravity → recombine, no engine rebuild', async ({ page }, testInfo) => {
    test.skip(!USER || !PASSWORD, 'PW_USER / PW_PASSWORD not provided')
    test.setTimeout(180_000)

    const pageErrors: string[] = []
    page.on('pageerror', (err) => pageErrors.push(String(err.message)))

    await login(page)
    await navTo(page, '组合装柜工作台', 'composite-page')

    // Fresh probe window: nothing before group creation should count.
    await resetProbe(page)

    const stamp = Date.now().toString(36).toUpperCase().slice(-6)
    const sku = `E2E-BOX-${stamp}`
    await page.getByTestId('ct-sku').fill(sku)
    await setNumber(page, 'batch-qty', 50)
    await page.getByTestId('btn-create-batch').click()
    await expect(page.getByTestId('batch-summary')).toHaveAttribute('data-active-count', '50', { timeout: 20_000 })
    await expect(page.getByTestId('composite-notice')).toContainText('50')

    // --- create 4×3 VIRTUAL_GROUP (50 = 4×12 + 2 remainder kept in last layer) ---
    const groupResp = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/composite/composites') && r.request().method() === 'POST',
      { timeout: 20_000 },
    )
    await page.getByTestId('btn-create-group').click()
    const groupJson = (await (await groupResp).json()) as { data?: { composite_id?: string; id?: string; layout_spec?: Record<string, unknown>; envelope?: Record<string, unknown> } }
    const v1CompositeId = String(groupJson.data?.composite_id || groupJson.data?.id || '')
    expect(v1CompositeId.length, 'created composite id').toBeGreaterThan(0)
    const layoutSpec = groupJson.data?.layout_spec || {}
    expect(Number(layoutSpec.remainder_count)).toBe(2)
    expect(String(layoutSpec.remainder_policy)).toBe('KEEP_AS_PARTIAL_LAYER')
    const envelope = groupJson.data?.envelope || {}
    expect(Number(envelope.height_mm)).toBe(1250) // 5 layers × 250 mm (last partial layer kept)

    const viewport = page.getByTestId('composite-viewport')
    await expect(viewport).toHaveAttribute('data-engine-ready', '1', { timeout: 15_000 })
    await expect(viewport).toHaveAttribute('data-member-count', '50')
    await expect(viewport).toHaveAttribute('data-composite-id', v1CompositeId)
    await expect(page.getByTestId('composite-status')).toHaveText('ACTIVE')
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '1')

    const afterCreate = await probeSnapshot(page)
    expect(afterCreate.engineInitsByLabel['composite-scene']).toBe(1)
    expect(afterCreate.engineAlive['composite-scene']).toBe(1)
    expect(afterCreate.rebuildsDuringMotion).toBe(0)
    expect(afterCreate.tweenStarts, 'initial scene mount creates no no-op tweens').toBe(0)
    const base1 = await memberPositions(page)
    expect(base1.ids.length).toBe(50)

    // --- 60 FPS sample on the plain 50-cargo scene ---
    await viewport.scrollIntoViewIfNeeded()
    await expect.poll(async () => (await probeSnapshot(page)).activeTweens, { timeout: 3000 }).toBe(0)
    const fpsSample = await page.evaluate(async () => {
      const w = window as unknown as { __spfMotion: { sampleFps: (ms: number, n: number) => Promise<Record<string, unknown>> } }
      return w.__spfMotion.sampleFps(1500, 50)
    })
    expect(Number(fpsSample.frames)).toBeGreaterThan(10)
    expect(Number(fpsSample.fps)).toBeGreaterThan(0)
    await testInfo.attach('fps-sample', { body: JSON.stringify(fpsSample, null, 2), contentType: 'application/json' })

    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'cr01-composite-group-50.png'), fullPage: true })

    // --- 3D hover + select (real pointer events on the WebGL canvas) ---
    const target = await pickVisibleMember(page)
    expect(target, 'a projected member inside the canvas').not.toBeNull()
    const beforeHover = await probeSnapshot(page)
    await page.mouse.move(target!.x - 8, target!.y - 6)
    await page.mouse.move(target!.x, target!.y, { steps: 6 })
    await expect.poll(async () => ((await probeSnapshot(page)).interactions.hover || 0), { timeout: 4000 })
      .toBeGreaterThan(beforeHover.interactions.hover || 0)
    await expect(viewport).toHaveAttribute('data-hover-id', /.+/)
    await expect.poll(async () => (await probeSnapshot(page)).tweensByKind['hover-lift'] || 0, { timeout: 3000 })
      .toBeGreaterThan(0)

    const beforeSelect = await probeSnapshot(page)
    await page.mouse.click(target!.x, target!.y)
    await expect.poll(async () => ((await probeSnapshot(page)).interactions.select || 0), { timeout: 4000 })
      .toBeGreaterThan(beforeSelect.interactions.select || 0)
    const selectedId = await viewport.getAttribute('data-selected-id')
    expect(selectedId && selectedId.length > 0, '3D click selects a member').toBeTruthy()
    await expect(page.getByTestId('selected-member-info')).toBeVisible()
    await expect.poll(async () => {
      const scale = await page.evaluate((id) => {
        const w = window as unknown as { __compositeProbe?: { meshPosition: (id: string) => { scale: number } | null } }
        return w.__compositeProbe?.meshPosition(id)?.scale ?? 0
      }, selectedId as string)
      return scale
    }, { timeout: 3000 }).toBeGreaterThan(1.02)
    await expect.poll(async () => (await probeSnapshot(page)).tweensByKind['select-pulse'] || 0, { timeout: 3000 })
      .toBeGreaterThan(0)

    // --- drag a member: preview MOVE only, persisted version must stay v1 ---
    await viewport.scrollIntoViewIfNeeded()
    const dragTarget = await pickVisibleMember(page)
    expect(dragTarget).not.toBeNull()
    const beforeDrag = await probeSnapshot(page)
    await page.mouse.move(dragTarget!.x, dragTarget!.y)
    await page.mouse.down()
    await page.mouse.move(dragTarget!.x + 80, dragTarget!.y + 26, { steps: 8 })
    const dragRespPromise = page.waitForResponse(
      (r) => r.url().includes(`/composite/composites/${v1CompositeId}/operations`) && r.request().method() === 'POST',
      { timeout: 20_000 },
    )
    await page.mouse.up()
    const dragResp = await dragRespPromise
    expect(dragResp.status()).toBeLessThan(300)
    await expect(viewport).toHaveAttribute('data-motion-state', 'rotating')
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-preview', 'true')
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-persisted', 'false')
    await expect(page.getByTestId('pending-op-tag')).toBeVisible()
    await expect.poll(async () => (await probeSnapshot(page)).tweenStarts, { timeout: 3000 })
      .toBeGreaterThan(beforeDrag.tweenStarts)
    await waitTweensSettled(page)
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '1')
    const afterDrag = await memberPositions(page)
    const dragShift = uniformShift(base1, afterDrag)
    expect(dragShift.count).toBe(50)
    expect(dragShift.magnitude, 'drag moved the whole group').toBeGreaterThan(10)
    expect(dragShift.maxDeviation, 'all 50 members shifted by the same vector').toBeLessThan(0.75)
    expect((await probeSnapshot(page)).interactions['drag-start'] || 0).toBeGreaterThan(0)
    expect((await probeSnapshot(page)).interactions['drag-end'] || 0).toBeGreaterThan(0)

    // --- preview MOVE X+100 (whole group, relative layout preserved) ---
    let before = await probeSnapshot(page)
    await clickOpAndWait(page, 'btn-op-move-x', v1CompositeId)
    await expect(viewport).toHaveAttribute('data-motion-state', 'rotating')
    await expect.poll(async () => (await probeSnapshot(page)).tweenStarts, { timeout: 3000 })
      .toBeGreaterThan(before.tweenStarts)
    await waitTweensSettled(page)
    let after = await memberPositions(page)
    let shift = uniformShift(base1, after)
    expect(shift.count).toBe(50)
    expect(shift.maxDeviation).toBeLessThan(0.6)
    expect(Math.abs(shift.shift.x - 100), `MOVE dx=100 expected x shift, got ${shift.shift.x}`).toBeLessThan(0.6)
    expect(Math.abs(shift.shift.y)).toBeLessThan(0.01)
    expect(Math.abs(shift.shift.z)).toBeLessThan(0.01)
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '1')

    // --- preview ROTATE 90° (rigid transform keeps pairwise distances) ---
    before = await probeSnapshot(page)
    await clickOpAndWait(page, 'btn-op-rotate', v1CompositeId)
    await expect(viewport).toHaveAttribute('data-motion-state', 'rotating')
    await expect.poll(async () => (await probeSnapshot(page)).tweenStarts, { timeout: 3000 })
      .toBeGreaterThan(before.tweenStarts)
    await waitTweensSettled(page)
    after = await memberPositions(page)
    const rotateDrift = pairwiseDistanceDrift(base1, after)
    expect(rotateDrift, 'ROTATE 90° preserves pairwise member distances').toBeLessThan(1.5)
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '1')

    // --- preview LIFT +300 (z), then commit it as v2 ---
    before = await probeSnapshot(page)
    await clickOpAndWait(page, 'btn-op-lift', v1CompositeId)
    await expect(viewport).toHaveAttribute('data-motion-state', 'rotating')
    await expect.poll(async () => (await probeSnapshot(page)).tweenStarts, { timeout: 3000 })
      .toBeGreaterThan(before.tweenStarts)
    await waitTweensSettled(page)
    const lifted = await memberPositions(page)
    const liftShift = uniformShift(base1, lifted)
    expect(liftShift.maxDeviation).toBeLessThan(0.6)
    expect(Math.abs(liftShift.shift.y - 300), `LIFT +300 expected up-axis +300, got ${liftShift.shift.y}`).toBeLessThan(0.6)

    const beforeCommit = await probeSnapshot(page)
    await clickOpAndWait(page, 'btn-op-commit', v1CompositeId)
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-persisted', 'true')
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-preview', 'false')
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '2')
    await expect(page.getByTestId('pending-op-tag')).toHaveCount(0)
    await expect(page.getByTestId('composite-notice')).toContainText('已提交')
    const committedHash = await page.getByTestId('composite-version').innerText()
    expect(committedHash).toMatch(/v2/)
    const afterCommit = await probeSnapshot(page)
    expect(afterCommit.canonicalWrites, 'only explicit commits count as canonical writes').toBe(beforeCommit.canonicalWrites + 1)
    expect(afterCommit.engineInitCount).toBe(1)

    // --- gravity drop preview: from persisted v2 (z=300) down to z=0 ---
    before = await probeSnapshot(page)
    await clickOpAndWait(page, 'btn-op-gravity', v1CompositeId)
    await expect(viewport).toHaveAttribute('data-motion-state', 'gravity')
    await expect(page.getByTestId('pending-op-tag')).toBeVisible()
    await expect.poll(async () => (await probeSnapshot(page)).tweensByKind['gravity-drop'] || 0, { timeout: 3000 })
      .toBeGreaterThan(0)
    await expect.poll(async () => (await probeSnapshot(page)).tweenStarts, { timeout: 3000 })
      .toBeGreaterThan(before.tweenStarts)
    await waitTweensSettled(page)
    const dropped = await memberPositions(page)
    const dropDelta = uniformShift(base1, dropped)
    expect(dropDelta.maxDeviation, 'members keep relative positions while landing').toBeLessThan(0.75)
    expect(dropDelta.magnitude, 'gravity returned members to ground-level base').toBeLessThan(0.75)
    const gravityShot = path.join(EVIDENCE_DIR, 'cr01-composite-gravity-preview.png')
    await page.screenshot({ path: gravityShot, fullPage: true })

    // --- commit gravity as v3 ---
    await clickOpAndWait(page, 'btn-op-commit', v1CompositeId)
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-persisted', 'true')
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '3')
    await expect(page.getByTestId('pending-op-tag')).toHaveCount(0)

    // --- recombine: new composite id v1, old superseded; engine still not rebuilt ---
    const recombinePattern = `/composite/composites/${v1CompositeId}/recombine`
    const recombineRespPromise = page.waitForResponse(
      (r) => r.url().includes(recombinePattern) && r.request().method() === 'POST',
      { timeout: 20_000 },
    )
    await page.getByTestId('btn-op-recombine').click()
    const recombineResp = await recombineRespPromise
    expect(recombineResp.status()).toBeLessThan(300)
    const recombineJson = (await recombineResp.json()) as { data?: { new_composite?: { id?: string; composite_id?: string } } }
    const v2CompositeId = String(recombineJson.data?.new_composite?.id || recombineJson.data?.new_composite?.composite_id || '')
    expect(v2CompositeId.length).toBeGreaterThan(0)
    expect(v2CompositeId).not.toBe(v1CompositeId)
    await expect(viewport).toHaveAttribute('data-composite-id', v2CompositeId)
    await expect(page.getByTestId('composite-version')).toHaveAttribute('data-persisted-version', '1')
    await waitTweensSettled(page)
    await expect(page.getByTestId('composite-notice')).toContainText('重组')

    // --- final motion invariants ---
    const finalSnap = await probeSnapshot(page)
    expect(finalSnap.engineInitCount, 'SceneEngine created exactly once for the whole session').toBe(1)
    expect(finalSnap.engineDisposeCount).toBe(0)
    expect(finalSnap.engineInitsByLabel['composite-scene']).toBe(1)
    expect(finalSnap.engineAlive['composite-scene']).toBe(1)
    expect(finalSnap.rebuildsDuringMotion, 'no engine rebuild while tweens were active').toBe(0)
    expect(finalSnap.stateLossEvents).toBe(0)
    expect(finalSnap.canonicalWrites, 'batch-entry + create + 2 commits + recombine').toBe(5)
    expect(finalSnap.activeTweens).toBe(0)
    expect(finalSnap.tweensByKind['transform'] || 0).toBeGreaterThan(0)
    expect(finalSnap.tweensByKind['gravity-drop'] || 0).toBeGreaterThan(0)
    expect(finalSnap.tweensByKind['select-pulse'] || 0).toBeGreaterThan(0)
    expect(finalSnap.tweensByKind['hover-lift'] || 0).toBeGreaterThan(0)

    // feedback log covers validation, transform, gravity, solving-commit and success states
    const feedbackStates = await page.evaluate(() => {
      const w = window as unknown as { __spfMotion?: { feedbackLog?: Array<{ state: string }> } }
      return (w.__spfMotion?.feedbackLog || []).map((f) => f.state)
    })
    const expectedStates = ['idle', 'validating', 'rotating', 'gravity', 'solving', 'success']
    const presentStates = Array.from(new Set(feedbackStates))
    for (const st of expectedStates) {
      expect(presentStates, `feedback state ${st} observed in browser`).toContain(st)
    }

    // CSS motion layer: page transition, panel stagger, status feedback animations
    const cssChecks = await page.evaluate(() => {
      const make = (state: string) => {
        const el = document.createElement('span')
        el.className = `motion-status-pill motion-state-${state}`
        el.style.position = 'fixed'
        el.style.left = '-9999px'
        document.body.appendChild(el)
        const cs = getComputedStyle(el)
        const out = { state, animationName: cs.animationName, animationDuration: cs.animationDuration }
        el.remove()
        return out
      }
      const read = (sel: string) => {
        const el = document.querySelector(sel)
        if (!el) return null
        const cs = getComputedStyle(el)
        return { animationName: cs.animationName, animationDuration: cs.animationDuration }
      }
      return {
        page: read('[data-testid="page-composite"]'),
        panel: read('[data-testid="batch-entry-card"]'),
        states: ['loading', 'solving', 'validating', 'success', 'error'].map(make),
      }
    })
    expect(cssChecks.page?.animationName).toBe('spf-page-in')
    expect(cssChecks.panel?.animationName).toBe('spf-panel-in')
    const byState: Record<string, { animationName: string; animationDuration: string }> = {}
    for (const s of cssChecks.states) byState[s.state] = s
    expect(byState.loading.animationName).toBe('spf-pulse')
    expect(byState.solving.animationName).toBe('spf-pulse')
    expect(byState.validating.animationName).toBe('spf-pulse')
    expect(byState.success.animationName).toBe('spf-pop')
    expect(byState.error.animationName).toBe('spf-shake')

    // --- in-app reduce-motion switch (html[data-v3-reduce-motion]) ---
    const appToggle = await page.evaluate(() => {
      const root = document.documentElement
      const w = window as unknown as { __spfMotion: { snapshot: () => Snapshot } }
      root.setAttribute('data-v3-reduce-motion', '1')
      root.dispatchEvent(new Event('v3:prefschange'))
      const on = w.__spfMotion.snapshot()
      const onVar = getComputedStyle(root).getPropertyValue('--motion-duration-slow').trim()
      const onInline = root.style.getPropertyValue('--motion-duration-slow')
      root.removeAttribute('data-v3-reduce-motion')
      root.dispatchEvent(new Event('v3:prefschange'))
      const off = w.__spfMotion.snapshot()
      const offVar = getComputedStyle(root).getPropertyValue('--motion-duration-slow').trim()
      return {
        onReduced: on.reducedMotion, onApp: on.appReduceMotion, onEffective: on.effectiveSelectedDuration,
        onVar, onInline, offReduced: off.reducedMotion, offVar,
      }
    })
    expect(appToggle.onReduced).toBe(true)
    expect(appToggle.onApp).toBe(true)
    expect(appToggle.onEffective).toBe(0)
    expect(appToggle.onVar).toBe('0ms')
    expect(appToggle.offReduced).toBe(false)
    expect(Number.parseFloat(appToggle.offVar)).toBeGreaterThan(0)

    const committedShot = path.join(EVIDENCE_DIR, 'cr01-composite-after-commit.png')
    await page.screenshot({ path: committedShot, fullPage: true })

    expect(pageErrors, `browser page errors: ${pageErrors.join(' | ')}`).toEqual([])

    const evidence = {
      generatedAt: new Date().toISOString(),
      spec: 'CR-01 Composite Loading Unit + P3-V motion (real Chromium)',
      cargo: { sku, quantity: 50, layout: { rows: 4, cols: 3 }, layoutSpec, envelope },
      compositeIds: { v1: v1CompositeId, recombined: v2CompositeId },
      fpsSample,
      motion: {
        snapshot: finalSnap,
        feedbackStates: presentStates,
        interactions: finalSnap.interactions,
        tweensByKind: finalSnap.tweensByKind,
        engineInitCount: finalSnap.engineInitCount,
        engineDisposeCount: finalSnap.engineDisposeCount,
        rebuildsDuringMotion: finalSnap.rebuildsDuringMotion,
        stateLossEvents: finalSnap.stateLossEvents,
        canonicalWrites: finalSnap.canonicalWrites,
      },
      geometry: {
        dragShift,
        moveXShift: { x: 100, observed: shift.shift, maxDeviation: shift.maxDeviation },
        liftShift: { expectedUp: 300, observed: liftShift.shift, maxDeviation: liftShift.maxDeviation },
        gravityReturn: { magnitude: dropDelta.magnitude, maxDeviation: dropDelta.maxDeviation },
        rotatePairwiseMaxDrift: rotateDrift,
      },
      css: cssChecks,
      appReduceMotionToggle: appToggle,
      pageErrors,
      screenshots: [
        'cr01-composite-group-50.png',
        'cr01-composite-gravity-preview.png',
        'cr01-composite-after-commit.png',
      ],
    }
    const file = await writeEvidence('cr01-p3v-composite-browser-evidence.json', evidence)
    await testInfo.attach('cr01-p3v-composite-browser-evidence.json', { path: file, contentType: 'application/json' })
  })

  test('Rule Center V2: six domains, evaluation, snapshot persist and expert HARD rejection', async ({ page }, testInfo) => {
    test.skip(!USER || !PASSWORD, 'PW_USER / PW_PASSWORD not provided')
    test.setTimeout(120_000)

    const pageErrors: string[] = []
    page.on('pageerror', (err) => pageErrors.push(String(err.message)))

    await login(page)
    await navTo(page, '规则中心 V2', 'rule-v2-page')

    await expect(page.getByTestId('rule-v2-catalog')).toBeVisible()
    await expect(page.getByTestId('rule-row-RC2-CARGO-001')).toBeVisible({ timeout: 15_000 })
    const tabs = page.getByRole('tab')
    await expect(tabs).toHaveCount(6)
    for (const domain of Object.keys(DOMAIN_TAB_LABELS)) {
      const tab = page.getByRole('tab', { name: new RegExp(DOMAIN_TAB_LABELS[domain]) })
      await tab.click()
      await expect(page.getByTestId(`rule-v2-section-${domain}`)).toBeVisible({ timeout: 5000 })
    }
    // back to stacking domain to show implemented + catalog-only honesty
    await page.getByRole('tab', { name: new RegExp(DOMAIN_TAB_LABELS.stacking_load_bearing) }).click()
    await expect(page.getByTestId('rule-row-RC2-STACK-003')).toBeVisible()

    // evaluation on a package without bearing evidence → unknowns kept, never guessed OK blindly
    await page.getByTestId('btn-rule-v2-eval').click()
    const result = page.getByTestId('rule-v2-eval-result')
    await expect(result).toBeVisible({ timeout: 10_000 })
    const evalStatus = await result.getAttribute('data-status')
    expect(['OK', 'CONDITIONAL', 'VIOLATION']).toContain(evalStatus)
    const snapshotHash = await result.getAttribute('data-snapshot-hash')
    expect(snapshotHash && snapshotHash.length).toBeGreaterThanOrEqual(16)
    const unknownsText = await page.getByTestId('rule-v2-unknowns').innerText()
    expect(unknownsText, 'missing bearing/stackability evidence yields UNKNOWN').toMatch(/UNKNOWN/)

    // deterministic hash: same input re-evaluated gives the same snapshot hash
    await page.getByTestId('btn-rule-v2-eval').click()
    await expect.poll(async () => result.getAttribute('data-snapshot-hash'), { timeout: 8000 }).toBe(snapshotHash)

    // persist snapshot
    await page.getByTestId('btn-rule-v2-eval-persist').click()
    await expect(result).toContainText('已保存快照', { timeout: 10_000 })

    const beforeExpert = await probeSnapshot(page)

    // expert knowledge: create DRAFT/ADVISORY, confirm with evidence, HARD promotion rejected (422)
    await page.getByTestId('btn-expert-create').click()
    await expect(page.getByTestId('rule-v2-notice')).toContainText('DRAFT', { timeout: 10_000 })
    await expect(page.getByTestId('expert-list')).toContainText('ADVISORY')
    await page.getByTestId('btn-expert-promote-hard').click()
    const errorAlert = page.getByTestId('rule-v2-error')
    await expect(errorAlert).toBeVisible({ timeout: 10_000 })
    await expect(errorAlert).toContainText('EXPERT_CANNOT_BE_HARD')
    const rejectionText = await errorAlert.innerText()
    // entry was confirmed (APPROVED) before the rejected HARD promotion
    await expect(page.getByTestId('expert-list')).toContainText('APPROVED')
    await expect(page.getByTestId('expert-list')).toContainText('qa-reviewer')

    // SOFT promotion succeeds and stays advisory
    await page.getByTestId('btn-expert-promote-soft').click()
    await expect(page.getByTestId('rule-v2-notice')).toContainText('SOFT', { timeout: 10_000 })
    await expect(page.getByTestId('expert-list')).toContainText('SOFT')

    const ruleRowExists = await page.getByTestId('rule-row-RC2-CARGO-001').count()
    const afterExpert = await probeSnapshot(page)
    expect(afterExpert.engineInitCount).toBe(beforeExpert.engineInitCount)

    const cssChecks = await page.evaluate(() => {
      const read = (sel: string) => {
        const el = document.querySelector(sel)
        if (!el) return null
        const cs = getComputedStyle(el)
        return { animationName: cs.animationName, animationDuration: cs.animationDuration }
      }
      const pill = document.querySelector('[data-testid="rule-v2-status"]') as HTMLElement | null
      return {
        page: read('[data-testid="page-rule-v2"]'),
        panel: read('[data-testid="rule-v2-eval-card"]'),
        pill: pill ? {
          state: pill.getAttribute('data-motion-state'),
          duration: pill.getAttribute('data-motion-duration'),
          easing: pill.getAttribute('data-motion-easing'),
        } : null,
      }
    })
    expect(cssChecks.page?.animationName).toBe('spf-page-in')
    expect(cssChecks.panel?.animationName).toBe('spf-panel-in')
    expect(cssChecks.pill?.state).toBeTruthy()

    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'cr01-rule-center-v2.png'), fullPage: true })
    expect(pageErrors, `browser page errors: ${pageErrors.join(' | ')}`).toEqual([])

    const evidence = {
      generatedAt: new Date().toISOString(),
      spec: 'CR-01 Rule Center V2 (real Chromium)',
      domainTabs: 6,
      evaluation: {
        status: evalStatus, snapshotHash, unknownsText,
        deterministicReevaluation: true, snapshotPersisted: true,
      },
      expertKnowledge: {
        createdStatus: 'DRAFT/ADVISORY', confirmedBy: 'qa-reviewer',
        hardPromotionRejected: true, rejectionText,
        rejectionCode: 'EXPERT_CANNOT_BE_HARD', softPromotion: 'SOFT', ruleRowVisible: ruleRowExists > 0,
      },
      css: cssChecks,
      motionSnapshot: afterExpert,
      pageErrors,
    }
    const file = await writeEvidence('cr01-rule-v2-browser-evidence.json', evidence)
    await testInfo.attach('cr01-rule-v2-browser-evidence.json', { path: file, contentType: 'application/json' })
  })
})

test.describe('P3-V reduced motion preference (real browser)', () => {
  test.use({ reducedMotion: 'reduce' })

  test('system prefers-reduced-motion collapses durations, skips tweens and still applies server state', async ({ page }, testInfo) => {
    test.skip(!USER || !PASSWORD, 'PW_USER / PW_PASSWORD not provided')
    test.setTimeout(120_000)

    const pageErrors: string[] = []
    page.on('pageerror', (err) => pageErrors.push(String(err.message)))

    await login(page)
    await navTo(page, '组合装柜工作台', 'composite-page')
    await resetProbe(page)

    const reducedState = await page.evaluate(() => {
      const root = document.documentElement
      const w = window as unknown as { __spfMotion: { snapshot: () => Snapshot } }
      const snap = w.__spfMotion.snapshot()
      const temp = document.createElement('span')
      temp.className = 'motion-status-pill motion-state-error'
      temp.style.position = 'fixed'
      temp.style.left = '-9999px'
      document.body.appendChild(temp)
      const cs = getComputedStyle(temp)
      const errorAnim = { name: cs.animationName, duration: cs.animationDuration }
      temp.remove()
      return {
        systemAttr: root.getAttribute('data-v3-system-reduce-motion'),
        reducedMotion: snap.reducedMotion,
        systemPrefers: snap.systemPrefersReducedMotion,
        effectiveSelected: snap.effectiveSelectedDuration,
        effectiveTween: snap.effectiveTweenDuration,
        cssVarSlow: getComputedStyle(root).getPropertyValue('--motion-duration-slow').trim(),
        inlineVarSlow: root.style.getPropertyValue('--motion-duration-slow'),
        liftScale: getComputedStyle(root).getPropertyValue('--motion-lift-scale').trim(),
        errorAnim,
      }
    })
    expect(reducedState.systemAttr).toBe('1')
    expect(reducedState.reducedMotion).toBe(true)
    expect(reducedState.systemPrefers).toBe(true)
    expect(reducedState.effectiveSelected).toBe(0)
    expect(reducedState.effectiveTween).toBe(0)
    expect(reducedState.cssVarSlow).toBe('0ms')
    expect(reducedState.inlineVarSlow).toBe('0ms')
    expect(reducedState.liftScale).toBe('1')

    // A smaller scene so the spec stays fast: 12 members, 4×3, one layer.
    const stamp = Date.now().toString(36).toUpperCase().slice(-6)
    const sku = `RED-BOX-${stamp}`
    await page.getByTestId('ct-sku').fill(sku)
    await setNumber(page, 'batch-qty', 12)
    await page.getByTestId('btn-create-batch').click()
    await expect(page.getByTestId('batch-summary')).toHaveAttribute('data-active-count', '12', { timeout: 20_000 })

    const groupRespPromise = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/composite/composites') && r.request().method() === 'POST',
      { timeout: 20_000 },
    )
    await page.getByTestId('btn-create-group').click()
    const groupJson = (await (await groupRespPromise).json()) as { data?: { composite_id?: string; id?: string } }
    const compositeId = String(groupJson.data?.composite_id || groupJson.data?.id || '')
    const viewport = page.getByTestId('composite-viewport')
    await expect(viewport).toHaveAttribute('data-engine-ready', '1', { timeout: 15_000 })
    await expect(viewport).toHaveAttribute('data-member-count', '12')
    await waitTweensSettled(page)
    const base = await memberPositions(page)
    expect(base.ids.length).toBe(12)

    // Selection feedback stays visible without any scale animation.
    // P3.1：组合编辑器改为双栏后可滚动高度增加，点击前必须先把视口滚入可视区，
    // 否则鼠标坐标仍指向屏幕外，点击不会命中 WebGL canvas。
    await viewport.scrollIntoViewIfNeeded()
    const target = await pickVisibleMember(page)
    expect(target).not.toBeNull()
    await page.mouse.click(target!.x, target!.y)
    await expect.poll(async () => {
      const state = await viewport.getAttribute('data-selected-id')
      return state || ''
    }, { timeout: 4000 }).not.toBe('')
    await expect.poll(async () => ((await probeSnapshot(page)).interactions.select || 0), { timeout: 4000 }).toBeGreaterThan(0)

    // Preview MOVE X+100: server state applies instantly, no tween is scheduled.
    await clickOpAndWait(page, 'btn-op-move-x', compositeId)
    await expect(page.getByTestId('op-result-banner')).toHaveAttribute('data-preview', 'true')
    await expect(viewport).toHaveAttribute('data-motion-state', 'rotating')
    await expect.poll(async () => {
      const next = await memberPositions(page)
      const shift = uniformShift(base, next)
      return shift.count === 12 ? Math.abs(shift.shift.x - 100) : 999
    }, { timeout: 4000 }).toBeLessThan(0.6)
    const snap = await probeSnapshot(page)
    expect(snap.tweenStarts, 'no render tween created under reduced motion').toBe(0)
    expect(snap.activeTweens).toBe(0)
    expect(snap.reducedMotion).toBe(true)
    expect(snap.engineInitCount).toBe(1)
    expect(snap.rebuildsDuringMotion).toBe(0)
    expect(snap.stateLossEvents).toBe(0)
    const feedbackStates = await page.evaluate(() => {
      const w = window as unknown as { __spfMotion?: { feedbackLog?: Array<{ state: string }> } }
      return (w.__spfMotion?.feedbackLog || []).map((f) => f.state)
    })
    expect(feedbackStates).toContain('validating')
    expect(feedbackStates).toContain('rotating')
    expect(feedbackStates).toContain('success')

    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'cr01-composite-reduced-motion.png'), fullPage: true })
    expect(pageErrors, `browser page errors: ${pageErrors.join(' | ')}`).toEqual([])

    const evidence = {
      generatedAt: new Date().toISOString(),
      spec: 'P3-V reduced motion (real Chromium, prefers-reduced-motion: reduce)',
      reducedState,
      scene: { compositeId, cargoCount: 12, layout: '4×3×1' },
      motionSnapshot: snap,
      feedbackStates: Array.from(new Set(feedbackStates)),
      pageErrors,
    }
    const file = await writeEvidence('cr01-p3v-reduced-motion-evidence.json', evidence)
    await testInfo.attach('cr01-p3v-reduced-motion-evidence.json', { path: file, contentType: 'application/json' })
  })
})
