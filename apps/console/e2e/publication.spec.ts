import {test,expect} from '@playwright/test'
import {readFileSync,existsSync} from 'node:fs'
import {join} from 'node:path'

test('target-only maintainer sees recorded merged PR, reviewed head and checked merge source',async({page})=>{
  const root=process.env.GRAFT_EVIDENCE_DIRECTORY
  const file=root?join(root,'publication-demo.json'):''
  test.skip(!file||!existsSync(file),'Requires Week 6 publication gate')
  const proof=JSON.parse(readFileSync(file,'utf8'))
  await page.goto('/')
  await page.getByLabel('Development identity').selectOption('maintainer')
  await page.getByRole('button',{name:'Sign in',exact:true}).click()
  await expect(page.getByRole('heading',{name:'Campaigns',exact:true})).toBeVisible()
  await page.goto('/campaigns/'+proof.campaign.id)
  const orders=page.locator('.targetcard').filter({hasText:/orders/i})
  await orders.getByRole('button',{name:'Attempt 1',exact:true}).click()
  await expect(orders.getByText('Recorded PR #'+proof.attempt.pull_request.pr_number,{exact:true})).toBeVisible()
  await expect(orders.getByText('Maintainer-edited head.',{exact:false})).toBeVisible()
  await expect(orders.getByRole('heading',{name:'Head and merge verification history'})).toBeVisible()
  await expect(orders.locator('tr').filter({hasText:'merge result'})).toContainText(/passed/i)
  await expect(orders.getByText('Recorded maintainer accepts verified head')).toBeVisible()
  await expect(orders.getByRole('button',{name:'Record review decision'})).toHaveCount(0)
  await expect(orders.getByRole('button',{name:'seed index',exact:true})).toHaveCount(0)
  await page.screenshot({path:'test-results/week6-merged-review.png',fullPage:true})
})
