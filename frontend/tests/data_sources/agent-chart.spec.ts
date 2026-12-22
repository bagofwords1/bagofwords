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
  const created = [await create(parent)]
  try {
    const childId = await create(child, created[0])
    created.unshift(childId)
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
    await expect(page.getByTestId('chart-detail')).toContainText(parent)
    await page.getByTestId('chart-open').click()
    await expect(page).toHaveURL(new RegExp(`/agents/folders/${childId}$`))
    await expect(page.getByTestId('folder-knowledge')).toContainText(child)
  } finally {
    // Innermost first: a folder must be empty to be deleted.
    for (const id of created) expect((await page.request.delete(`/api/folders/${id}`, { headers })).ok()).toBeTruthy()
  }
})
