import { expect, test } from '../fixtures/feature-test'

test('org chart: switch views, open folders, search and follow a card', async ({ page }) => {
  const cookie = (await page.context().cookies()).find(c => ['auth.token', 'auth_token'].includes(c.name))
  const authorization = 'Bearer ' + decodeURIComponent(cookie!.value).replace(/^Bearer /, '')
  const session = await page.request.get('/api/users/whoami', { headers: { authorization } })
  const headers = { authorization, 'X-Organization-Id': (await session.json()).organizations[0].id }
  const stamp = Date.now()
  const create = async (name: string, parent_id?: string) => {
    const response = await page.request.post('/api/folders', { headers, data: { name, parent_id } })
    expect(response.ok()).toBeTruthy()
    return (await response.json()).id
  }
  const parent = `Chart parent ${stamp}`, child = `Chart child ${stamp}`
  const rule = `Chart rule ${stamp}`
  let ruleId = ''
  const created = [await create(parent)]
  try {
    const childId = await create(child, created[0])
    created.unshift(childId)
    const made = await page.request.post('/api/instructions', { headers, data: { title: rule, text: rule, folder_ids: [childId] } })
    expect(made.ok(), await made.text()).toBeTruthy()
    ruleId = (await made.json()).id
    await page.goto('/agents')
    await page.getByTestId('open-chart').click()
    await expect(page.getByTestId('open-chart')).toHaveAttribute('aria-current', 'page')

    // Search opens the folders that hide a match.
    await page.getByPlaceholder('Find an agent or folder…').fill(child)
    const card = page.getByRole('treeitem', { name: child })
    await expect(card).toBeInViewport()
    await page.getByPlaceholder('Find an agent or folder…').press('Escape')

    const parentCard = page.getByRole('treeitem', { name: parent })
    await expect(parentCard).toHaveAttribute('aria-expanded', 'true')
    await parentCard.getByTestId('chart-toggle').click()
    await expect(card).toHaveCount(0)
    await parentCard.getByTestId('chart-toggle').click()
    await card.click()
    const pane = page.getByTestId('chart-pane')
    await expect(pane.getByTestId('pane-header')).toContainText(child)
    await expect(page).toHaveURL(new RegExp(`/agents/chart\\?pane=folders/${childId}$`))

    // The pane has the sections the tree has rows for, and opens instructions in place.
    await pane.getByTestId('pane-tab-instructions').click()
    await pane.getByText(rule).click()
    await expect(pane.getByTestId('pane-tab-instructions')).toHaveAttribute('aria-current', 'page')
    // The menu runs down the side of the content.
    const [first, second] = await Promise.all(['overview', 'instructions'].map(key => pane.getByTestId('pane-tab-' + key).boundingBox()))
    expect(second!.y).toBeGreaterThan(first!.y + first!.height - 1)
    expect(second!.x).toBe(first!.x)
    await pane.getByTestId('pane-tab-overview').click()
    await expect(pane.getByTestId('folder-knowledge')).toBeVisible()
    await pane.getByTestId('pane-close').click()
    await expect(pane).toBeHidden()

    // Step into a folder, and out again with Back and with the arrow.
    await parentCard.dblclick()
    await expect(page.getByTestId('chart-levels')).toContainText(parent)
    await expect(page).toHaveURL(new RegExp(`/agents/chart\\?in=${created[1]}$`))
    await expect(pane).toBeHidden()
    await page.goBack()
    await expect(page.getByTestId('chart-levels')).toHaveCount(0)
    // The button shows on hover; retry while the chart is still gliding.
    await expect(async () => {
      await page.mouse.move(0, 0)
      await parentCard.hover()
      await parentCard.getByTestId('chart-enter').click({ timeout: 1000 })
    }).toPass()
    await page.getByTestId('chart-up').click()
    await expect(page.getByTestId('chart-levels')).toHaveCount(0)
    await expect(card).toBeVisible()

    // An open pane follows the level, Back included.
    await page.goto(`/agents/chart?in=${childId}&pane=folders/${childId}`)
    await expect(pane.getByTestId('pane-header')).toContainText(child)
    await page.getByTestId('chart-levels').getByRole('button', { name: parent }).click()
    await expect(pane.getByTestId('pane-header')).toContainText(parent)
    await page.goBack()
    await expect(pane.getByTestId('pane-header')).toContainText(child)
  } finally {
    if (ruleId) await page.request.delete(`/api/instructions/${ruleId}`, { headers })
    // Innermost first: a folder must be empty to be deleted.
    for (const id of created) expect((await page.request.delete(`/api/folders/${id}`, { headers })).ok()).toBeTruthy()
  }
})
