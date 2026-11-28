import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
test('owner creates, retries, reloads, resolves and inspects a real draft; viewer sees scoped records', async ({
  page,
}) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'Campaigns', exact: true }),
  ).toBeVisible()
  await page.getByRole('link', { name: 'New campaign' }).click()
  await page.getByLabel('Seed repository').selectOption('101')
  await page.getByLabel('pom.xml', { exact: true }).check()
  await page
    .getByLabel('billing/src/main/java/example/service/Calls.java', {
      exact: true,
    })
    .check()
  // Validation error before choosing a scope.
  await page.getByRole('button', { name: 'Create draft' }).click()
  await expect(page.getByRole('alert')).toContainText('at least one target')
  const repoCheckbox = (name: string) => page.getByRole('checkbox', {
    name: new RegExp('^graft-demo/' + name + '\\s', 'i'),
  })
  for (const name of ['orders', 'search', 'reporting', 'archive']) {
    await repoCheckbox(name).check()
  }
  const orders = page.locator('.targetoption').filter({ has: repoCheckbox('orders') })
  await orders.getByRole('checkbox', { name: /orders-primary/ }).check()
  await orders.getByLabel('Unmapped service').fill('orders-secondary')
  await orders.getByRole('button', { name: 'Add gap' }).click()
  const keys: string[] = []
  const ids: string[] = []
  // First request reaches real API and commits; simulate response being lost.
  await page.route('**/v1/campaigns', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    keys.push(route.request().headers()['idempotency-key'])
    const response = await route.fetch()
    const body = await response.json()
    ids.push(body.id)
    if (keys.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })
  await page.getByRole('button', { name: 'Create draft' }).click()
  await expect(page.getByRole('alert')).toContainText('Connection interrupted')
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page).toHaveURL(/\/campaigns\/[a-f0-9-]+$/, { timeout: 15000 })
  expect(keys.length).toBe(2)
  expect(keys[0]).toBe(keys[1])
  expect(ids[0]).toBe(ids[1])
  const id = ids[0]
  await expect(
    page.getByRole('heading', { name: 'example:client → 4.2.1' }),
  ).toBeVisible()
  await expect(page.getByText('orders-secondary · production')).toBeVisible()
  await page.reload()
  await expect(
    page.getByRole('heading', { name: 'Target decisions' }),
  ).toBeVisible()
  await page.getByRole('link', { name: 'Edit draft' }).click()
  await expect(page.getByLabel('pom.xml', { exact: true })).toBeChecked()
  await expect(
    page.getByRole('checkbox', { name: /orders-primary/ }),
  ).toBeChecked()
  await expect(page.getByText('orders-secondary · production')).toBeVisible()
  await page.getByRole('link', { name: 'Cancel' }).click()
  await page.locator('a.back').click()
  await expect(
    page.getByRole('link', { name: id.slice(0, 8), exact: true }),
  ).toHaveCount(1)
  await page.getByRole('link', { name: id.slice(0, 8), exact: true }).click()
  // Resolve the exact browser-created queued draft via the Week 2 worker.
  const root = resolve(process.cwd(), '../..')
  execFileSync(
    resolve(root, '.venv/bin/python'),
    [
      '-m',
      'services.worker.preview',
      '--campaign',
      id,
      '--output',
      process.env.GRAFT_EVIDENCE_DIRECTORY!,
      '--maven',
      process.env.MAVEN!,
      '--java',
      process.env.JAVA!,
    ],
    { cwd: root, env: process.env, timeout: 120000, stdio: 'pipe' },
  )
  await page.reload()
  await expect(
    page.getByText('Preview resolved', { exact: false }),
  ).toBeVisible()
  await expect(
    page.locator('.targetcard').filter({ hasText: /search/i }),
  ).toContainText('Needs review')
  await expect(
    page.getByText('ambiguous binding', { exact: true }),
  ).toBeVisible()
  const search = page.locator('.targetcard').filter({ hasText: /search/i })
  await search.getByRole('button', { name: 'Failure evidence' }).click()
  const link = search.getByRole('link', {
    name: 'Download failure report JSON',
  })
  await expect(link).toBeVisible()
  const href = await link.getAttribute('href')
  const response = await page.request.get(href!)
  expect(response.ok()).toBe(true)
  expect((await response.json()).reason).toBe('ambiguous_binding')
  await page.screenshot({
    path: 'test-results/resolved-preview.png',
    fullPage: true,
  })
  await page.getByRole('button', { name: 'Switch' }).click()
  await page.getByLabel('Development identity').selectOption('viewer')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('link', { name: id.slice(0, 8), exact: true }).click()
  await expect(page.locator('.targetcard')).toHaveCount(1)
  await expect(page.locator('.targetcard')).toContainText('orders')
  await expect(page.getByRole('link', { name: 'Edit draft' })).toHaveCount(0)
  expect((await page.request.get(href!)).status()).toBe(404)
})
test('admin registers, updates and retires a workload through console', async ({
  page,
}) => {
  await page.goto('/')
  await page.getByLabel('Development identity').selectOption('admin')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('link', { name: /Workloads/ }).click()
  await page.getByRole('button', { name: 'Register workload' }).click()
  await page
    .getByRole('combobox', { name: 'Repository', exact: true })
    .selectOption('102')
  await expect(
    page
      .getByRole('combobox', { name: 'Profile', exact: true })
      .locator('option'),
  ).not.toHaveCount(1)
  await page
    .getByRole('combobox', { name: 'Profile', exact: true })
    .selectOption({ index: 1 })
  await page
    .getByRole('combobox', { name: 'Module', exact: true })
    .selectOption({ index: 1 })
  const service = 'browser-' + Date.now()
  await page.getByLabel('Service', { exact: true }).fill(service)
  await page.getByLabel('Reporter subject').fill('browser-fixture')
  await page.getByRole('button', { name: 'Register', exact: true }).click()
  const row = page.locator('.targetcard').filter({ hasText: service })
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: 'Update freshness' }).click()
  await row.getByLabel('Freshness seconds').fill('900')
  await row.getByLabel('Reason').fill('Browser test update')
  await row.getByRole('button', { name: 'Save freshness' }).click()
  await expect(row).toContainText('900s')
  await row.getByRole('button', { name: 'Retire workload' }).click()
  await row.getByLabel('Reason').fill('Browser test retirement')
  await row.getByRole('button', { name: 'Confirm retirement' }).click()
  await expect(row).toContainText('Retired')
  await expect(
    row.getByRole('button', { name: 'Retire workload' }),
  ).toHaveCount(0)
})
