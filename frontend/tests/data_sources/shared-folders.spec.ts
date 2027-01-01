import { expect, test, type Page } from '../fixtures/feature-test'

// Folders live inline in the "Agents" section of Knowledge Explorer: each row
// has an expand chevron (named after the folder, aria-expanded), an open button
// (the folder name, titled with it) and, for managers, New subfolder / Folder
// settings / Share.
const agentsTree = (page: Page) => page.getByRole('region', {name:'Agents'})
const folderRow = (page: Page, name: string) => agentsTree(page).locator('div')
  .filter({has: page.getByTitle(name, {exact:true})})
  .filter({has: page.getByRole('button', {name:'Folder settings', exact:true})}).last()
const expandFolder = (page: Page, name: string) =>
  agentsTree(page).getByRole('button', {name, exact:true, expanded:false}).click()

const apiHeaders = async (page: Page) => {
  const cookie = (await page.context().cookies()).find(c => ['auth.token', 'auth_token'].includes(c.name))!
  const token = decodeURIComponent(cookie.value).replace(/^Bearer /, '')
  const headers = {Authorization: 'Bearer ' + token}
  const who = await (await page.request.get('/api/users/whoami', {headers})).json()
  return {...headers, 'X-Organization-Id': who.organizations[0].id}
}

const createFolder = async (page: Page, name: string) => {
  await agentsTree(page).getByRole('button', {name:'New folder', exact:true}).first().click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox', {name:'Folder name'}).fill(name)
  await dialog.getByRole('button', {name:'Create', exact:true}).click()
  await expect(dialog).toBeHidden()
  await expect(agentsTree(page).getByTitle(name, {exact:true})).toBeVisible()
}

test('create and rename an organization folder in Knowledge Explorer', async ({page}) => {
  const original = 'Marketing ' + Date.now()
  const renamed = original + ' campaigns'
  await page.goto('/agents')
  await createFolder(page, original)
  await folderRow(page, original).getByRole('button', {name:'Folder settings', exact:true}).click()
  const dialog = page.getByRole('dialog')
  await dialog.locator('form input').fill(renamed)
  await dialog.getByRole('button', {name:'Rename', exact:true}).click()
  await expect(dialog).toBeHidden()
  await expect(agentsTree(page).getByTitle(renamed, {exact:true})).toBeVisible()
  await expect(agentsTree(page).getByTitle(original, {exact:true})).toHaveCount(0)
  // The rename is persisted, not only shown.
  const rows = await (await page.request.get('/api/folders', {headers: await apiHeaders(page)})).json()
  expect(rows.folders.some((f:{name:string}) => f.name === renamed)).toBeTruthy()
})

test('browse a 64-level hierarchy and move a leaf between same-named subfolders', async ({page}, testInfo) => {
  test.setTimeout(150_000)
  const scopedHeaders = await apiHeaders(page)
  const names = Array.from({length:64}, (_, i) => i === 0 ? 'Deep QA ' + Date.now() : 'Planning region ' + i)
  names[63] = 'Customer acquisition and retention '.repeat(4).trim()
  const seed = async (segments: string[], parent_id?: string) => {
    const response = await page.request.post('/api/folders/ensure', {headers: scopedHeaders, data:{parent_id,path_segments:segments}})
    expect(response.ok(), await response.text()).toBeTruthy()
    return (await response.json()).id
  }
  const parent = await seed(names)
  const source = await seed(['East','Campaigns','Quarterly review'], parent)
  const destination = await seed(['West','Campaigns'], parent)
  await page.goto('/agents')
  const tree = agentsTree(page)
  for (const name of [...names,'East','Campaigns']) await expandFolder(page, name)
  await expect(tree.getByTitle('Quarterly review', {exact:true})).toBeVisible()
  await folderRow(page, 'Quarterly review').getByRole('button', {name:'Folder settings', exact:true}).click()
  await page.getByRole('dialog').getByRole('button', {name:'Move folder', exact:true}).click()
  // Settings closes as the move dialog opens; address the move dialog by its title.
  const dialog = page.getByRole('dialog').filter({has: page.getByRole('heading', {name:'Move Quarterly review?', exact:true})})
  // The two "Campaigns" folders are told apart by their full path.
  const westPath = [...names, 'West', 'Campaigns'].join(' / ')
  await expect(dialog.getByRole('combobox', {name:'To'}).locator('option', {hasText: westPath})).toHaveCount(1)
  await dialog.getByRole('combobox', {name:'To'}).selectOption({label: westPath})
  // Expanding 64 levels queues three knowledge requests per folder; the move
  // preview waits behind them on a busy runner, so allow it more than 5 s.
  await expect(dialog.getByText('Inherited access stays the same.')).toBeVisible({timeout: 30_000})
  await page.screenshot({path:testInfo.outputPath('move-preview.png')})
  const [moveResponse] = await Promise.all([
    page.waitForResponse(response => response.url().endsWith('/' + source + '/placement')
      && response.request().method() === 'PUT' && !response.request().postDataJSON().preview),
    dialog.getByRole('button',{name:'Move folder',exact:true}).click(),
  ])
  expect(moveResponse.ok(), await moveResponse.text()).toBeTruthy()
  await expect(dialog).toBeHidden()
  const rows = await (await page.request.get('/api/folders',{headers:scopedHeaders})).json()
  expect(rows.folders.find((f:{id:string})=>f.id===source).parent_id).toBe(destination)
  // The tree opens the destination and shows the leaf there.
  await expect(tree.getByRole('button', {name:'West', exact:true, expanded:true})).toBeVisible()
  await expect(tree.getByTitle('Quarterly review', {exact:true})).toBeVisible()

  await folderRow(page, 'Quarterly review').getByRole('button', {name:'Share', exact:true}).click()
  const share = page.getByRole('dialog').filter({has: page.getByRole('heading', {name:'Share “Quarterly review”', exact:true})})
  await expect(share.getByText('People with access')).toBeVisible()
  const inherited = share.getByText('Can manage · Via', {exact:false})
  await expect(inherited).toBeVisible()
  await share.getByRole('combobox').selectOption('Manager')
  await expect(share.getByRole('combobox')).toHaveValue('Manager')
  page.once('dialog', confirmation => confirmation.accept())
  await share.getByRole('checkbox', {name:'Inherit access from parent'}).uncheck()
  await expect(inherited).toHaveCount(0)
  await share.getByRole('checkbox', {name:'Inherit access from parent'}).check()
  await expect(inherited).toBeVisible()
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:820})
    const box = await share.boundingBox()
    expect(box!.x).toBeGreaterThanOrEqual(0)
    expect(box!.x + box!.width).toBeLessThanOrEqual(width)
    expect(await page.locator('body').evaluate(e=>e.scrollWidth <= window.innerWidth)).toBeTruthy()
    await page.screenshot({path:testInfo.outputPath('share-'+width+'.png')})
  }
  // The inherited grant links to the folder it comes from.
  await share.getByRole('button',{name:'Can manage · Via '+names[0]}).click()
  await expect(page.getByRole('dialog').getByRole('heading', {name:'Share “' + names[0] + '”', exact:true})).toBeVisible()
})

// Roles is enterprise-gated (custom_roles). CI's Playwright stack runs
// unlicensed, as audit-log.spec.ts notes, so skip there. Without the license
// the Roles tab falls back to Members with no notice to detect, so ask
// /api/license with the same rule the UI uses (useEnterprise's hasFeature).
test('manage folder access in Roles', async ({page}, testInfo) => {
  const license = await page.request.get('/api/license')
  const info = license.ok() ? await license.json() : {}
  const features: string[] = info?.features || []
  test.skip(!info?.licensed || (features.length > 0 && !features.includes('custom_roles')),
    'Roles need an enterprise license with custom_roles on this stack')
  const scoped = await apiHeaders(page)
  const stamp = Date.now()
  const home = 'Channels ' + stamp
  const path = home + ' / Acquisition'
  const ensured = await page.request.post('/api/folders/ensure', {headers:scoped, data:{path_segments:[home, 'Acquisition']}})
  expect(ensured.ok(), await ensured.text()).toBeTruthy()
  await page.goto('/settings/members?tab=roles')
  await page.getByRole('button', {name:'New Role'}).click()
  await page.locator('#role-name').fill('Campaign editors '+stamp)
  await page.getByTestId('role-tab-access').click()
  await page.getByTestId('role-add-access').click()
  await page.getByPlaceholder('Search…', {exact:true}).fill(path)
  await page.getByRole('button', {name: 'Acquisition ' + home, exact:true}).click()
  const level = page.getByRole('combobox', {name:path})
  await expect(level.locator('option:checked')).toHaveText('Can query')
  await level.selectOption({label:'Can manage'})
  await page.screenshot({path:testInfo.outputPath('roles-folder.png')})
  await page.getByTestId('role-save').click()
  await page.getByTestId('role-row-Campaign editors '+stamp).click()
  await page.getByTestId('role-tab-access').click()
  await expect(level.locator('option:checked')).toHaveText('Can manage')
})

test('drag an agent between a nested folder and root', async ({page}, testInfo) => {
  test.setTimeout(150_000)
  const scoped = await apiHeaders(page)
  const post = async (path:string, data:object) => {
    const response = await page.request.post('/api/' + path, {headers:scoped,data})
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const stamp = Date.now()
  const home = 'Channels ' + stamp
  const acquisition = await post('folders/ensure', {path_segments:[home, 'Acquisition']})
  const agent = await post('data_sources', {name:'Attribution '+stamp, type:'sqlite',
    config:{database:':memory:'}, credentials:{}, auth_policy:'system_only'})

  await page.goto('/agents')
  const tree = agentsTree(page)
  const row = tree.locator('[draggable=true]').filter({hasText:agent.name}).first()
  const dialog = page.getByRole('dialog')
  const drag = async (target: ReturnType<Page['locator']>, shot: string, expected: string | null) => {
    await row.scrollIntoViewIfNeeded()
    await row.dragTo(target)
    await expect(dialog.getByRole('heading')).toHaveText(`Move ${agent.name}?`)
    await expect(dialog.getByRole('button',{name:'Move agent',exact:true})).toBeEnabled()
    await page.screenshot({path:testInfo.outputPath(shot)})
    // After a move the tree refetches its agents, and until that answer
    // arrives it still lists the agent where it was. A drag started in that
    // window carries the old folder, and dropping it on that folder is
    // (rightly) ignored. Wait for the refetch that shows the move.
    const refreshed = page.waitForResponse(async r => r.request().method() === 'GET'
      && new URL(r.url()).pathname === '/api/data_sources' && r.ok()
      && (await r.json()).some((a:{id:string, folder_id?:string|null}) => a.id === agent.id && (a.folder_id || null) === expected))
    const [response] = await Promise.all([page.waitForResponse(r=>r.url().endsWith(agent.id+'/placement') &&
      r.request().method() === 'PUT' && !r.request().postDataJSON().preview), dialog.getByRole('button',{name:'Move agent',exact:true}).click()])
    expect(response.ok()).toBeTruthy()
    await expect(dialog).toBeHidden()
    await refreshed
    const persisted = await page.request.get('/api/data_sources/'+agent.id,{headers:scoped})
    expect((await persisted.json()).folder_id).toBe(expected)
  }
  await expandFolder(page, home)
  await drag(folderRow(page, 'Acquisition'), 'drag-to-folder.png', acquisition.id)
  // The agent is now listed inside the (expanded) nested folder; drop it on the
  // section header, which is the organization root.
  await expect(tree.getByRole('button', {name:'Acquisition', exact:true, expanded:true})).toBeVisible()
  await drag(tree.getByText('Agents', {exact:true}), 'drag-to-root.png', null)
})

test('drag an agent from the bottom of a long list into a top-level folder', async ({page}, testInfo) => {
  test.setTimeout(180_000)
  const scoped = await apiHeaders(page)
  const post = async (path:string, data:object) => {
    const response = await page.request.post('/api/' + path, {headers:scoped,data})
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const stamp = Date.now()
  // Sorts after any agent other specs leave behind, so ours fill the bottom.
  const prefix = `Zz bulk ${stamp} `
  const folder = await post('folders/ensure', {path_segments:['Long list ' + stamp]})
  const created: {id:string, name:string}[] = []
  try {
    for (let i = 0; i < 40; i++) created.push(await post('data_sources', {name:prefix + String(i).padStart(2, '0'),
      type:'sqlite', config:{database:':memory:'}, credentials:{}, auth_policy:'system_only'}))

    await page.setViewportSize({width:1360, height:720})
    await page.goto('/agents')
    const tree = agentsTree(page)
    const mine = tree.locator('[draggable=true]').filter({hasText:prefix})
    await expect(mine).toHaveCount(40)
    const scroller = tree.locator('xpath=ancestor::div[contains(@class,"overflow-y-auto")][1]')
    await scroller.evaluate(el => { el.scrollTop = el.scrollHeight })
    const row = mine.last()
    await row.scrollIntoViewIfNeeded()
    const name = (await row.locator('span[dir=auto]').first().innerText()).trim()
    const agent = created.find(a => a.name === name)!
    const header = folderRow(page, 'Long list ' + stamp)
    // The scenario: the destination is scrolled out of view.
    await expect(header).not.toBeInViewport()

    const start = (await row.boundingBox())!
    const box = (await scroller.boundingBox())!
    const x = box.x + box.width / 2
    await page.mouse.move(start.x + start.width / 2, start.y + start.height / 2)
    await page.mouse.down()
    await page.mouse.move(x, box.y + box.height / 2, {steps:5})
    // The root target ("Agents") pins to the top while dragging.
    await expect(tree.locator('[data-drag-sticky]')).toHaveClass(/sticky/)
    const pinned = (await tree.locator('[data-drag-sticky]').boundingBox())!
    expect(Math.round(pinned.y)).toBe(Math.round(box.y))
    // Rest just under the pinned header (inside the top edge band) and keep
    // dragover events coming until the folder is comfortably in view.
    const comfortablyVisible = () => header.evaluate((h, top) => {
      const sc = h.closest('.overflow-y-auto')!.getBoundingClientRect()
      const r = h.getBoundingClientRect()
      return r.top >= top + 90 && r.bottom <= sc.bottom - 60
    }, box.y)
    let jiggle = 0
    await expect.poll(async () => {
      await page.mouse.move(x, pinned.y + pinned.height + 10 + (jiggle++ % 2))
      return comfortablyVisible()
    }, {timeout:30_000, intervals:[100]}).toBe(true)
    // Leave the edge band (stops scrolling) before aiming at the folder.
    await page.mouse.move(x, box.y + box.height / 2)
    const target = (await header.boundingBox())!
    await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, {steps:3})
    await page.mouse.up()

    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading')).toHaveText(`Move ${agent.name}?`)
    await page.screenshot({path:testInfo.outputPath('long-list-drop.png')})
    const [response] = await Promise.all([page.waitForResponse(r => r.url().endsWith(agent.id + '/placement') &&
      r.request().method() === 'PUT' && !r.request().postDataJSON().preview), dialog.getByRole('button',{name:'Move agent',exact:true}).click()])
    expect(response.ok()).toBeTruthy()
    const persisted = await page.request.get('/api/data_sources/' + agent.id, {headers:scoped})
    expect((await persisted.json()).folder_id).toBe(folder.id)
  } finally {
    for (const a of created) await page.request.delete('/api/data_sources/' + a.id, {headers:scoped})
  }
})

test('create and reopen a rule in the selected folder', async ({page}) => {
  await page.goto('/agents')
  const name = 'Routing ' + Date.now()
  await createFolder(page, name)
  await agentsTree(page).getByTitle(name, {exact:true}).click()
  const panel = page.getByTestId('folder-knowledge')
  await panel.getByRole('button', {name:/^Instructions/}).click()
  await panel.getByRole('button', {name:'+ Add', exact:true}).click()
  await page.getByRole('textbox', {name:'Untitled instruction'}).fill('Paid attribution')
  await page.locator('.ProseMirror').first().fill('Use the attribution agent for customer acquisition cost.')
  await page.getByRole('button', {name:'Create', exact:true}).click()
  await expect(page.getByRole('textbox', {name:'Untitled instruction'})).toBeHidden()
  await agentsTree(page).getByTitle(name, {exact:true}).click()
  await panel.getByRole('button', {name:/^Instructions/}).click()
  await panel.getByText('Paid attribution', {exact:true}).click()
  await expect(page.getByText('Use the attribution agent for customer acquisition cost.', {exact:true}).first()).toBeVisible()
})

test('create a rule from the folder tree Instructions +', async ({page}) => {
  await page.goto('/agents')
  const name = 'Tree add ' + Date.now()
  await createFolder(page, name)
  await expandFolder(page, name)
  // The + sits on the folder's Instructions row, like an agent's Instructions group.
  const add = agentsTree(page).getByTestId('folder-tree-add-instruction')
  await add.locator('xpath=..').hover()
  await add.click()
  // The create form opens already scoped to the folder.
  await expect(page.getByRole('textbox', {name:'Untitled instruction'})).toBeVisible()
  await expect(page.getByRole('button', {name: new RegExp(name)}).last()).toBeVisible()
  await page.getByRole('textbox', {name:'Untitled instruction'}).fill('Tree rule')
  await page.locator('.ProseMirror').first().fill('Created from the folder tree.')
  await page.getByRole('button', {name:'Create', exact:true}).click()
  await expect(page.getByRole('textbox', {name:'Untitled instruction'})).toBeHidden()
  // Saved into the folder: its Instructions list now carries the rule.
  await agentsTree(page).getByTitle(name, {exact:true}).click()
  const panel = page.getByTestId('folder-knowledge')
  await panel.getByRole('button', {name:/^Instructions/}).click()
  await expect(panel.getByText('Tree rule', {exact:true})).toBeVisible()
})

test('upload a file from the folder tree Files +', async ({page}) => {
  await page.goto('/agents')
  const name = 'Tree upload ' + Date.now()
  await createFolder(page, name)
  await expandFolder(page, name)
  const add = agentsTree(page).getByTestId('folder-tree-add-file')
  await add.locator('xpath=..').hover()
  const chooser = page.waitForEvent('filechooser')
  await add.click()
  await (await chooser).setFiles({name: 'tree-notes.txt', mimeType: 'text/plain', buffer: Buffer.from('Uploaded from the folder tree.')})
  // Lands in the folder's Files panel, and the tree's Files count follows.
  const panel = page.getByTestId('folder-knowledge')
  await expect(panel.getByText('tree-notes.txt', {exact:true})).toBeVisible()
  await expect(agentsTree(page).getByTestId('folder-tree-count-files')).toHaveText('1')
})

test('a folder Evals row works like an agent Evals group', async ({page}) => {
  await page.goto('/agents')
  const name = 'Tree evals ' + Date.now()
  await createFolder(page, name)
  await expandFolder(page, name)
  const tree = agentsTree(page)
  // Counts sit last on every row, so they line up whether or not a row has
  // hover actions (Evals used to draw its count 16px off Instructions/Files).
  const counts = ['instructions', 'files', 'evals'].map(kind => tree.getByTestId('folder-tree-count-' + kind))
  await expect(counts[2]).toHaveText('0')
  const edges = await Promise.all(counts.map(async c => {
    const box = (await c.boundingBox())!
    return Math.round(box.x + box.width)
  }))
  expect(new Set(edges).size).toBe(1)

  // "+" with no suite yet: name one first, then a new test opens in it,
  // scoped to the folder.
  const add = tree.getByTestId('folder-tree-add-test')
  await add.locator('xpath=..').hover()
  await add.click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox', {name:'Suite name'}).fill('Tree suite')
  await dialog.getByRole('button', {name:'Create', exact:true}).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByText('New test case', {exact:true})).toBeVisible()
  await expect(page.getByText(name, {exact:true}).last()).toBeVisible()
  await expect(tree.getByText('Tree suite', {exact:true})).toBeVisible()

  // A test in the suite: the row counts tests, as an agent's Evals group does,
  // and the suite opens like a folder with the test inside.
  const headers = await apiHeaders(page)
  const folders = await (await page.request.get('/api/folders', {headers})).json()
  const folderId = folders.folders.find((f: any) => f.name === name).id
  const suites = await (await page.request.get(`/api/folders/${folderId}/knowledge/evals`, {headers})).json()
  const created = await page.request.post(`/api/folders/${folderId}/knowledge/evals/${suites[0].id}/cases`, {
    headers, data: {name: 'Monthly admissions', prompt_json: {content: 'How many admissions this month?'}, expectations_json: {spec_version: 1, rules: []}},
  })
  expect(created.ok()).toBeTruthy()
  await page.reload()
  await expandFolder(page, name)
  await expect(tree.getByTestId('folder-tree-count-evals')).toHaveText('1')
  await tree.getByRole('button', {name:'Evals', exact:true, expanded:false}).click()
  await expect(tree.getByText('Tree suite', {exact:true})).toBeVisible()
  await tree.getByText('Tree suite', {exact:true}).click()
  await tree.getByText('How many admissions this month?', {exact:true}).click()
  await expect(page.getByText('Edit test case', {exact:true})).toBeVisible()
})

test('draft folder evals are promoted from the editor and in bulk', async ({page}) => {
  await page.goto('/agents')
  const name = 'Draft evals ' + Date.now()
  await createFolder(page, name)
  const headers = await apiHeaders(page)
  const folders = await (await page.request.get('/api/folders', {headers})).json()
  const folderId = folders.folders.find((f: any) => f.name === name).id
  const evals = `/api/folders/${folderId}/knowledge/evals`
  const suite = await (await page.request.post(evals, {headers, data: {name: 'Draft suite'}})).json()
  for (const content of ['First draft?', 'Second draft?', 'Third draft?']) {
    const made = await (await page.request.post(`${evals}/${suite.id}/cases`, {
      headers, data: {name: content, prompt_json: {content}, expectations_json: {spec_version: 1, rules: []}},
    })).json()
    const drafted = await page.request.patch(`/api/tests/cases/${made.id}/status`, {headers, data: {status: 'draft'}})
    expect(drafted.ok()).toBeTruthy()
  }
  await page.reload()
  await expandFolder(page, name)
  const tree = agentsTree(page)
  await tree.getByRole('button', {name:'Evals', exact:true, expanded:false}).click()
  await tree.getByText('Draft suite', {exact:true}).click()
  const badges = tree.getByText('Draft', {exact:true})
  await expect(badges).toHaveCount(3)

  await tree.getByText('First draft?', {exact:true}).click()
  await expect(page.getByTestId('eval-draft-badge')).toBeVisible()
  await page.getByTestId('eval-promote').click()
  await expect(page.getByTestId('eval-promote')).toHaveCount(0)
  await expect(badges).toHaveCount(2)

  // The table promotes only the drafts among the ticked tests, and the tree follows.
  await tree.getByRole('button', {name:'Evals', exact:true}).last().click()
  await expect(page.locator('tr[data-case-id]')).toHaveCount(3)
  await page.locator('thead input[type=checkbox]').check()
  await page.getByTestId('promote-selected').click()
  await expect(page.getByTestId('promote-selected')).toHaveCount(0)
  await expect(badges).toHaveCount(0)
  const cases = await (await page.request.get(`${evals}/${suite.id}/cases`, {headers})).json()
  expect(cases.map((c: any) => c.status)).toEqual(['active', 'active', 'active'])
})
