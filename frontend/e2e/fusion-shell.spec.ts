import { test, expect } from '@playwright/test'

/**
 * Fusion shell smoke E2E against an isolated running instance (default :8012).
 *
 * Credentials are never committed: set PW_USER / PW_PASSWORD for the isolated
 * verification account. If they are missing the test is skipped rather than
 * hard-coding any account.
 */
const USER = process.env.PW_USER || ''
const PASSWORD = process.env.PW_PASSWORD || ''

test.describe('Simple Packing Fusion shell', () => {
  test.skip(!USER || !PASSWORD, 'PW_USER / PW_PASSWORD not provided')

  test('login gate, dockview workbench panels and page navigation', async ({ page }) => {
    const consoleErrors: string[] = []
    page.on('pageerror', (err) => consoleErrors.push(String(err.message)))

    await page.goto('/')
    await expect(page).toHaveTitle(/Simple Packing Fusion/)
    await expect(page.getByRole('button', { name: /登\s*录/ })).toBeVisible()

    // Login gate: the username field starts readOnly to calm autofill, then unlocks on focus.
    await page.locator('#username').click()
    await page.locator('#username').fill(USER)
    await page.locator('#password').click()
    await page.locator('#password').fill(PASSWORD)
    await page.getByRole('button', { name: /登\s*录/ }).click()

    // Shell + unified workbench: four dockable panels are present after login.
    await expect(page.getByText('简易智能装箱工作台')).toBeVisible({ timeout: 15_000 })
    // P3.1 空态引导文案也含 "Cargo Dock"；精确匹配 Dock 面板标题避免严格模式歧义。
    await expect(page.getByText('Cargo Dock · 货物工作区')).toBeVisible()
    await expect(page.getByText('3D Viewport')).toBeVisible()
    await expect(page.getByText('Inspector')).toBeVisible()
    await expect(page.getByText('Diagnostics')).toBeVisible()
    await expect(page.getByTestId('v561-config-group')).toBeVisible()
    await page.screenshot({ path: 'e2e-artifacts/01-workbench.png' })

    // Navigate to customer rules and back to the packing workspace.
    await page.getByRole('menuitem', { name: '客户规则中心' }).click()
    await expect(page.getByText('客户规则中心').first()).toBeVisible({ timeout: 10_000 })
    await page.screenshot({ path: 'e2e-artifacts/02-customer-rules.png' })

    await page.getByRole('menuitem', { name: '简易智能装箱' }).click()
    await expect(page.getByText('3D Viewport')).toBeVisible()

    // Logout returns to the login gate.
    await page.getByRole('button', { name: /退出登录/ }).click()
    await expect(page.getByRole('button', { name: /登\s*录/ })).toBeVisible({ timeout: 10_000 })

    expect(consoleErrors).toEqual([])
  })
})
