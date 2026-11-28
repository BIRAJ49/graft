import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

test('owner inspects verified attempts and pauses and resumes a campaign', async ({ page }) => {
  const evidence = process.env.GRAFT_EVIDENCE_DIRECTORY
  test.skip(!evidence, 'Requires the Week 5 workflow gate')
  const demo = JSON.parse(readFileSync(join(evidence!, 'workflow-demo.json'), 'utf8'))
  await page.goto('/')
  await page.getByLabel('Development identity').selectOption('owner')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Campaigns', exact: true })).toBeVisible()
  await page.goto('/campaigns/' + demo.campaign.id)
  const orders = page.locator('.targetcard').filter({
    has: page.getByRole('heading', { name: 'graft-demo/orders', exact: true }),
  })
  await orders.getByRole('button', { name: 'Attempt 1', exact: true }).click()
  await expect(orders.getByRole('heading', { name: 'Attempt 1 · ready' })).toBeVisible()
  await orders.getByRole('button', { name: 'validation', exact: true }).click()
  const link = orders.getByRole('link', { name: 'Download validation JSON' })
  await expect(link).toBeVisible()
  const response = await page.request.get((await link.getAttribute('href'))!)
  expect(response.ok()).toBe(true)
  expect((await response.json()).scope_complete).toBe(true)
  await page.getByRole('button', { name: 'Pause campaign' }).click()
  await page.getByLabel('Reason', { exact: true }).fill('Browser verification pause')
  await page.getByRole('button', { name: 'Confirm pause' }).click()
  await page.getByRole('button', { name: 'Resume campaign' }).click()
  await page.getByLabel('Reason', { exact: true }).fill('Browser verification resume')
  await page.getByRole('button', { name: 'Confirm resume' }).click()
  await expect(page.getByRole('button', { name: 'Pause campaign' })).toBeVisible()
  await page.screenshot({path:'test-results/week5-verified-attempt.png',fullPage:true})
})
