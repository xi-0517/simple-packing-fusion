import { test, expect, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * P3.1 browser acceptance against an isolated running instance (:8012).
 *
 * Covers the P3.1 product convergence that is not exercised by the CR-01/P3-V
 * specs: single "screen" Gizmo, free manual placement as the default transport
 * mode (path collision decoupled from final-position validation), and the
 * Composite Editor → main workbench handoff of a member-less UNITIZED_LOAD
 * single physical entity.
 *
 * Credentials come from PW_USER / PW_PASSWORD; when absent the specs skip.
 * The handoff draft in localStorage is only a cross-page hint; authoritative
 * data still goes through V351 parse-session amendment + Validator/confirm.
 */
const USER = process.env.PW_USER || ''
const PASSWORD = process.env.PW_PASSWORD || ''
const HERE = path.dirname(fileURLToPath(import.meta.url))
const EVIDENCE_DIR = path.resolve(HERE, '../../reports/evidence')

type TransportProbe = {
  mode: 'free' | 'physical'
  label: string
  pathCollision: boolean
  finalPositionCheck: boolean
}

function writeEvidence(name: string, data: unknown): string {
  fs.mkdirSync(EVIDENCE_DIR, { recursive: true })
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

async function setNumber(page: Page, testId: string, value: number): Promise<void> {
  const locator = page.getByTestId(testId)
  const tag = await locator.evaluate((el) => el.tagName)
  const input = tag === 'INPUT' ? locator : locator.locator('input').first()
  await input.click()
  await input.fill(String(value))
  await input.blur()
}

test.describe('P3.1 free placement, screen-only Gizmo and composite handoff (real browser)', () => {
  test.skip(!USER || !PASSWORD, 'PW_USER / PW_PASSWORD not provided')

  test('screen-only Gizmo and free manual placement are the default UI', async ({ page }) => {
    const pageErrors: string[] = []
    page.on('pageerror', (e) => pageErrors.push(e.message))
    await login(page)

    // Create a fresh cargo entry so the shared 3D lab has an editable pool.
    await page.getByTestId('manual-cargo-form-toggle').click()
    const fill = async (placeholder: string, value: string) => {
      const el = page.getByPlaceholder(placeholder)
      await el.click()
      await el.fill(value)
    }
    await fill('操作人（署名）', 'qa-p31')
    await fill('品名', `P31-E2E-${Date.now().toString(36).slice(-5)}`)
    await fill('长 mm', '1200')
    await fill('宽 mm', '900')
    await fill('高 mm', '700')
    await fill('重量 kg', '30')
    await page.getByRole('button', { name: '新增并拆分 ID' }).click()
    await page.getByTestId('manual-cargo-form-toggle').click()

    await page.getByTestId('v561-manual-adjust').click()
    await page.getByTestId('manual-create-btn').click()
    await expect(page.getByTestId('lab-canvas')).toBeVisible({ timeout: 15_000 })

    // Default transport mode must be "free": path collision off, final pose check on.
    await expect(page.getByTestId('lab-transport-mode')).toHaveAttribute('data-transport-mode', 'free')
    await expect(page.getByTestId('lab-free-mode')).toHaveAttribute('aria-checked', 'true')
    const transport = await page.evaluate(() => {
      const w = window as unknown as { __labProbe?: { transportMode?: () => TransportProbe } }
      return w.__labProbe?.transportMode?.() ?? null
    })
    expect(transport).toMatchObject({
      mode: 'free',
      pathCollision: false,
      finalPositionCheck: true,
    })

    // Gizmo UI exposes only 关 / 屏幕; engine receives 'screen' when enabled.
    const gizmoOptions = await page.getByTestId('lab-manip-mode').locator('.ant-segmented-item').allInnerTexts()
    expect(gizmoOptions.map((s) => s.trim())).toEqual(['关', '屏幕'])
    const manipMode = await page.evaluate(() => {
      const w = window as unknown as { __labProbe?: { v562?: () => { manipMode?: string } } }
      return w.__labProbe?.v562?.()?.manipMode ?? null
    })
    expect(manipMode).toBe('screen')

    await page.screenshot({ path: 'e2e-artifacts/p31-free-mode.png' })
    writeEvidence('p31-free-placement-browser-evidence.json', {
      transport,
      gizmoOptions,
      manipMode,
      pageErrors,
      verifiedAt: new Date().toISOString(),
    })
    expect(pageErrors).toEqual([])
  })

  test('member-less UNITIZED_LOAD handoff into the main workbench', async ({ page }) => {
    const pageErrors: string[] = []
    page.on('pageerror', (e) => pageErrors.push(e.message))
    await login(page)
    await page.evaluate(() => { window.localStorage.removeItem('spf.composite.handoff') })

    await page.getByTestId('cargo-quick-composite').click()
    await expect(page.getByTestId('composite-page')).toBeVisible({ timeout: 15_000 })

    const stamp = Date.now().toString(36).toUpperCase().slice(-6)
    const name = `E2E-单实体-${stamp}`
    await page.getByTestId('unitized-name').fill(name)
    const noMembers = page.getByTestId('unitized-no-members')
    if ((await noMembers.getAttribute('aria-checked')) !== 'true') {
      await noMembers.click()
    }
    await expect(noMembers).toHaveAttribute('aria-checked', 'true')
    await setNumber(page, 'unitized-outer-l', 1200)
    await setNumber(page, 'unitized-outer-w', 1000)
    await setNumber(page, 'unitized-outer-h', 1250)
    await setNumber(page, 'unitized-gross', 210)
    await setNumber(page, 'unitized-tare', 25)
    await page.getByTestId('btn-create-unitized').click()

    await expect(page.getByTestId('composite-kind-tag')).toContainText('UNITIZED_LOAD', { timeout: 15_000 })
    const unitizedId = await page.getByTestId('composite-viewport').getAttribute('data-composite-id')
    expect(unitizedId).toBeTruthy()
    await expect(page.getByTestId('btn-add-to-formal')).toBeEnabled()

    // UNITIZED_LOAD is a single entity: EXPAND must be refused by the server (422).
    await page.getByTestId('btn-op-expand').click()
    await expect(page.getByTestId('composite-error')).toContainText('EXPAND_UNSUPPORTED_UNITIZED', { timeout: 15_000 })

    await page.getByTestId('btn-add-to-formal').click()
    await expect(page.getByTestId('page-simple-packing')).toBeVisible({ timeout: 15_000 })
    const panel = page.getByTestId('cargo-handoff-panel')
    await expect(panel).toHaveAttribute('data-count', '1')

    await page.getByTestId(`cargo-handoff-adopt-${unitizedId}`).click()
    await expect(page.getByTestId('cargo-handoff-notice')).toContainText('写入待装清单', { timeout: 15_000 })
    await expect(panel).toHaveAttribute('data-count', '0')
    await expect(page.getByTestId('manual-cargo-card')).toContainText(name)

    await page.screenshot({ path: 'e2e-artifacts/p31-handoff-adopted.png' })
    writeEvidence('p31-composite-handoff-browser-evidence.json', {
      unitizedId,
      name,
      expandRefusal: 'EXPAND_UNSUPPORTED_UNITIZED',
      adoptedIntoPendingCargo: true,
      pageErrors,
      verifiedAt: new Date().toISOString(),
    })
    expect(pageErrors).toEqual([])
  })
})
