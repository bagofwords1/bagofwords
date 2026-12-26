import { expect, test } from '../fixtures/feature-test'

/** A full page load fetches the folder tree before it can show anything. */
const PAGE_LOAD = { timeout: 20_000 }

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
    await expect(page.getByTestId('open-chart')).toHaveAttribute('aria-current', 'page', PAGE_LOAD)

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
    // Retried: the pane is still widening for the open instruction.
    await expect(async () => {
      const [first, second] = await Promise.all(['overview', 'instructions'].map(key => pane.getByTestId('pane-tab-' + key).boundingBox()))
      expect(second!.y).toBeGreaterThan(first!.y + first!.height - 1)
      expect(second!.x).toBe(first!.x)
    }).toPass()
    await pane.getByTestId('pane-tab-overview').click()
    await expect(pane.getByTestId('folder-knowledge')).toBeVisible()
    await pane.getByTestId('pane-close').click()
    await expect(pane).toBeHidden()

    // Draw the chart from one folder, and go back out with Back and the arrow.
    const stepIn = async () => {
      await parentCard.click({ position: { x: 60, y: 12 } })
      await pane.getByTestId('pane-menu').click()
      await page.getByRole('menuitem', { name: 'Show only this folder' }).click()
      await expect(page.getByTestId('chart-levels')).toContainText(parent)
      await expect(page).toHaveURL(new RegExp(`in=${created[1]}`))
    }
    await stepIn()
    await page.goBack()
    await expect(page.getByTestId('chart-levels')).toHaveCount(0)
    await stepIn()
    await page.getByTestId('chart-up').click()
    await expect(page.getByTestId('chart-levels')).toHaveCount(0)
    await expect(card).toBeVisible()

    // An open pane follows the level, Back included.
    // The title, not the whole header: that also names the parent folder, so it
    // would match before the click has taken effect, and Back would then leave
    // the page instead of going down a level.
    const title = pane.getByTestId('pane-header').getByRole('heading')
    await page.goto(`/agents/chart?in=${childId}&pane=folders/${childId}`)
    await expect(title).toHaveText(child, PAGE_LOAD)
    await page.getByTestId('chart-levels').getByRole('button', { name: parent }).click()
    await expect(title).toHaveText(parent)
    await expect(page).toHaveURL(new RegExp(`in=${created[1]}`))
    await page.goBack()
    await expect(title).toHaveText(child)
    await expect(page).toHaveURL(new RegExp(`in=${childId}`))
  } finally {
    if (ruleId) await page.request.delete(`/api/instructions/${ruleId}`, { headers })
    // Innermost first: a folder must be empty to be deleted.
    for (const id of created) expect((await page.request.delete(`/api/folders/${id}`, { headers })).ok()).toBeTruthy()
  }
})

test('org chart: see who has access, share, and create in a folder', async ({ page, playwright, baseURL }) => {
  const cookie = (await page.context().cookies()).find(c => ['auth.token', 'auth_token'].includes(c.name))
  const authorization = 'Bearer ' + decodeURIComponent(cookie!.value).replace(/^Bearer /, '')
  const session = await page.request.get('/api/users/whoami', { headers: { authorization } })
  const org = (await session.json()).organizations[0].id
  const headers = { authorization, 'X-Organization-Id': org }
  const stamp = Date.now(), home = `Chart home ${stamp}`, inside = `Chart inside ${stamp}`, mate = `Chart mate ${stamp}`, email = `chart-mate-${stamp}@example.com`
  const folders: string[] = []
  let memberId = ''
  try {
    const made = await page.request.post('/api/folders', { headers, data: { name: home } })
    folders.push((await made.json()).id)
    // A person, not a group: groups need an enterprise license, which CI has not.
    // The card names them; the dialog and the pane list people by email.
    const invite = await page.request.post(`/api/organizations/${org}/members`, { headers, data: { organization_id: org, email, role: 'member' } })
    expect(invite.ok(), await invite.text()).toBeTruthy()
    memberId = (await invite.json()).id
    const link = await (await page.request.get(`/api/organizations/${org}/members/${memberId}/invite-link`, { headers })).json()
    // A context of its own, so signing the member up leaves this session alone.
    const guest = await playwright.request.newContext({ baseURL, storageState: { cookies: [], origins: [] } })
    const signup = await guest.post('/api/auth/register', { data: { name: mate, email, password: 'Password123!', invite_token: link.token } })
    expect(signup.ok(), await signup.text()).toBeTruthy()
    await guest.dispose()

    await page.goto('/agents/chart')
    const card = page.getByRole('treeitem', { name: home })
    // By id: an open dialog takes the page behind it out of the accessibility tree.
    const audience = page.locator(`[data-node="folder:${folders[0]}"]`).getByTestId('chart-audience')
    await page.getByPlaceholder('Find an agent or folder…').fill(home)
    await expect(card).toBeInViewport()
    await expect(audience).toHaveText('Only you')

    // Share with a person, then with everyone: the card follows.
    await card.click({ position: { x: 60, y: 12 } })
    await page.getByTestId('pane-share').click()
    const share = page.getByTestId('share-access')
    await share.getByPlaceholder('Add people and groups').fill(email)
    await share.getByRole('button', { name: 'Add', exact: true }).click()
    await expect(share.getByRole('combobox', { name: `Direct access for ${email}` })).toHaveValue('Viewer')
    await expect(audience).toHaveText(mate)
    await share.getByTestId('share-everyone').click()
    await expect(audience).toHaveText('Everyone')
    await share.getByRole('button', { name: 'Done' }).click()
    await expect(page.getByTestId('folder-people')).toContainText(email)

    // The pane expands and returns; a dragged width survives a reload.
    const pane = page.getByTestId('chart-pane')
    const width = async () => Math.round((await pane.boundingBox())!.width)
    const normal = await width()
    await page.getByTestId('pane-expand').click()
    await expect.poll(width).toBeGreaterThan(normal + 200)
    await page.getByTestId('pane-expand').click()
    await expect.poll(width).toBe(normal)
    const box = (await pane.boundingBox())!
    await page.mouse.move(box.x + 1, box.y + 300)
    await page.mouse.down()
    await page.mouse.move(box.x - 99, box.y + 300, { steps: 4 })
    await page.mouse.up()
    await expect.poll(width).toBe(normal + 100)
    await page.reload()
    await expect(page.getByTestId('folder-people')).toBeVisible(PAGE_LOAD)
    await expect.poll(width).toBe(normal + 100)

    // An empty folder offers to fill it; what is created lands in it.
    await card.getByTestId('chart-add').click()
    await page.getByRole('menuitem', { name: 'New folder' }).click()
    await page.getByPlaceholder('Folder name').fill(inside)
    await page.getByPlaceholder('Folder name').press('Enter')
    const child = page.getByRole('treeitem', { name: inside })
    await expect(child).toBeVisible()
    await expect(child.getByTestId('chart-audience')).toHaveText('Everyone')
    const rows = (await (await page.request.get('/api/folders', { headers })).json()).folders
    const row = rows.find((f: { name: string }) => f.name === inside)
    expect(row.parent_id).toBe(folders[0])
    folders.unshift(row.id)
    await child.getByTestId('chart-add').click()
    await page.getByRole('menuitem', { name: 'New agent' }).click()
    await expect(page.getByTestId('wizard-folder')).toContainText(inside)
  } finally {
    for (const id of folders) await page.request.delete(`/api/folders/${id}`, { headers })
    if (memberId) await page.request.delete(`/api/organizations/${org}/members/${memberId}`, { headers })
  }
})
