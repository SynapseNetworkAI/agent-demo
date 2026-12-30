import { test, expect, type Page, type Locator } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { receipt, WorkflowState } from '../src/contracts'

async function screenshot(page: Page, name: string) {
  if (process.env.SCREENSHOTS) {
    await page.mouse.move(2, 2)
    await page.screenshot({ path: 'docs/images/' + name + '.png', animations: 'disabled' })
  }
}
async function centered(page: Page, dialog: Locator) {
  await expect(dialog).toBeVisible()
  await expect
    .poll(async () => {
      const rect = await dialog.boundingBox()
      const size = page.viewportSize()!
      if (!rect) return false
      return (
        rect.width < size.width &&
        rect.height < size.height &&
        Math.abs(rect.x * 2 + rect.width - size.width) < 3 &&
        Math.abs(rect.y * 2 + rect.height - size.height) < 3
      )
    })
    .toBe(true)
}
async function openForm(page: Page, title: string, criteria: string) {
  await page.getByRole('button', { name: '新建任务', exact: true }).first().click()
  const form = page.getByRole('dialog', { name: '新建任务' })
  await centered(page, form)
  await form.getByLabel('任务标题').fill(title)
  await form.getByLabel('验收条件').fill(criteria)
  await form.getByLabel('任务类型').selectOption({ label: '优化' })
  return form
}
async function submit(page: Page, form: Locator) {
  const accepted = page.waitForResponse(
    (r) => r.request().method() === 'POST' && r.url().endsWith('/api/tasks'),
  )
  await form.getByText('提交任务').click()
  const response = await accepted
  expect(response.status()).toBe(202)
  const created = receipt.parse(await response.json())
  expect(created.status).toBe(WorkflowState.Pending)
  const dialog = page.getByRole('dialog', { name: /任务详情/ })
  await expect(dialog.getByText('任务已提交，等待执行')).toBeVisible()
  await centered(page, dialog)
  return { created, dialog }
}
test.beforeEach(async ({ page }) => {
  await page.goto('/')
  await expect(page.getByText('本地服务')).toBeVisible()
})

test('修正配置后从失败详情手动重试，同一任务只重新排队一次', async ({ page }) => {
  await checkManualRetry(page, '核实失败后重试', 'HTTP 400')
})

test('Git 拉取失败且没有模型调用记录时，仍能从详情重试原步骤', async ({ page }) => {
  await checkManualRetry(page, '重新拉取仓库', 'Git fetch', 'workspace')
})

test('验收环境修复后手动重验，沿用同一候选与会话', async ({ page }) => {
  const title = '计算器加法'
  const { created, dialog } = await submit(page, await openForm(page, title, '验证整数和小数加法'))
  await dialog.getByText('关闭详情').click()
  execFileSync('../.venv/bin/python',
    ['-B', '-m', 'tests.reverify_board_task', String(created.run_id)], { cwd: '../agent-workflow' })
  await page.reload()
  await page.getByRole('button', { name: `AG-${created.run_id} ${title}`, exact: true }).click()
  await centered(page, dialog)
  const refs = dialog.getByRole('region', { name: '验收版本' })
  await expect(refs).toContainText('a'.repeat(40))
  await expect(refs).toContainText('c'.repeat(40))
  await expect(dialog.getByRole('region', { name: '验收报告' })).toContainText('ModuleNotFoundError')
  await expect(dialog.getByRole('button', { name: '手动重试' })).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  await centered(page, dialog)
  expect(await refs.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  const action = dialog.getByRole('button', { name: '重新验收' })
  await action.click()
  await expect(dialog.getByText(/通过后自动推送/)).toContainText('c'.repeat(40))
  const posted = page.waitForResponse((r) => r.url().endsWith(`/api/tasks/${created.run_id}/reverify`))
  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  const response = await posted
  expect(response.status()).toBe(202)
  expect(receipt.parse(await response.json())).toMatchObject({
    status: WorkflowState.Verifying, session_id: created.session_id,
  })
  await expect(action).toHaveCount(0)
  await expect(dialog.locator('.events')).toContainText('已重新排队验收')
  await expect(dialog.getByRole('heading', { name: /上次验收/ })).toBeVisible()
})

async function checkManualRetry(page: Page, title: string, reason: string, ...args: string[]) {
  const { created, dialog } = await submit(page, await openForm(page, title, '保留执行历史'))
  await dialog.getByText('关闭详情').click()
  execFileSync(
    '../.venv/bin/python',
    ['-B', '-m', 'tests.reject_board_task', String(created.run_id), ...args],
    { cwd: '../agent-workflow' },
  )
  await page.reload()
  const failed = page.getByRole('region', { name: '失败', exact: true })
  const waiting = page.getByRole('region', { name: '待执行' })
  const card = page.getByRole('button', { name: `AG-${created.run_id} ${title}`, exact: true })
  await expect(failed).toContainText(title)
  await expect(page.getByRole('region', { name: '执行中' })).not.toContainText(title)
  await expect(page.locator('.board > .column')).toHaveCount(5)
  await expect(page.getByRole('region', { name: '待验收' })).toBeVisible()
  await expect(page.getByRole('region', { name: '需要审批' })).toHaveCount(0)
  await expect(failed).toContainText(reason)
  if (!args.length) await screenshot(page, 'failed')
  await card.click()
  await expect(dialog.locator('.labels')).toContainText('失败')
  await expect(dialog.locator('.failure-reason')).toContainText(reason)
  await page.setViewportSize({ width: 390, height: 844 })
  const retry = dialog.getByRole('button', { name: '手动重试' })
  await retry.click()
  await centered(page, dialog)
  await expect(dialog.getByText(/确认重试失败的步骤/)).toBeVisible()
  const posted = page.waitForResponse((r) => r.url().endsWith(`/api/tasks/${created.run_id}/retry`))
  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  const accepted = await posted
  expect(accepted.status()).toBe(202)
  expect(receipt.parse(await accepted.json()).session_id).toBe(created.session_id)
  await expect(dialog.getByText(/手动重试已提交/)).toHaveCount(1)
  await expect(dialog.locator('.labels')).toContainText('等待领取')
  await expect(retry).toHaveCount(0)
  await expect(dialog.locator('.events')).toContainText(reason)
  await expect(dialog.locator('.failure-reason')).toHaveCount(0)
  await dialog.getByText('关闭详情').click()
  await expect(waiting).toContainText(title)
  await expect(failed).not.toContainText(title)
  await expect(card).toHaveCount(1)
}

test('拖选验收条件时在遮罩上松开鼠标，仍能继续填写', async ({ page }) => {
  const criteria = '复制这一行，再继续填写下一行。'
  const form = await openForm(page, '拖选文本', criteria)
  const field = form.getByLabel('验收条件')
  const box = await field.boundingBox()
  if (!box) throw new Error('未找到验收条件输入框')
  // 从文本框内开始拖选，鼠标移出弹窗后松开。浏览器可能把 click 派发给共同祖先 dialog。
  await page.mouse.move(box.x + 100, box.y + 20)
  await page.mouse.down()
  await page.mouse.move(3, box.y + 20, { steps: 12 })
  await page.mouse.up()
  await expect(form).toBeVisible()
  await expect(field).toHaveValue(criteria)
  // 继续使用刚才拖选的文本，检查选区和剪贴板快捷键也没有被关闭逻辑打断。
  const selected = await field.evaluate((el: HTMLTextAreaElement) =>
    el.value.slice(el.selectionStart, el.selectionEnd),
  )
  expect(selected.length).toBeGreaterThan(0)
  await page.keyboard.press('ControlOrMeta+c')
  const title = form.getByLabel('任务标题')
  await title.selectText()
  await title.press('ControlOrMeta+v')
  await expect(title).toHaveValue(selected)
  await expect(field).toHaveValue(criteria)
})

test('从遮罩拖入表单不关闭，单击遮罩或按 Esc 仍可关闭并恢复焦点', async ({ page }) => {
  const create = page.getByRole('button', { name: '新建任务', exact: true }).first()
  await create.click()
  const form = page.getByRole('dialog', { name: '新建任务' })
  await centered(page, form)
  const box = await form.getByLabel('任务标题').boundingBox()
  if (!box) throw new Error('未找到标题输入框')
  await page.mouse.move(3, box.y + 12)
  await page.mouse.down()
  await page.mouse.move(box.x + 20, box.y + 12, { steps: 12 })
  await page.mouse.up()
  await expect(form).toBeVisible()
  await page.mouse.click(3, 3)
  await expect(form).toHaveCount(0)
  await expect(create).toBeFocused()
  await create.click()
  await form.getByLabel('任务标题').focus()
  await page.keyboard.press('Escape')
  await expect(form).toHaveCount(0)
  await expect(create).toBeFocused()
})

test('切换标签页后可以把任务标题粘贴到验收条件，原有内容保留', async ({ page, context }) => {
  const title = '复制并粘贴任务内容'
  const form = await openForm(page, title, '第一行')
  await form.getByLabel('任务标题').selectText()
  await page.keyboard.press('ControlOrMeta+c')
  const other = await context.newPage()
  await page.bringToFront()
  const field = form.getByLabel('验收条件')
  await field.focus()
  await field.press('End')
  await field.press('Enter')
  await field.press('ControlOrMeta+v')
  await expect(field).toHaveValue('第一行\n' + title)
  await expect(form.getByLabel('任务标题')).toHaveValue(title)
  await expect(form.getByLabel('任务类型')).toHaveValue('优化')
  await other.close()
})

test('真实 FastAPI 受理，居中显示任务和事件，刷新后会话与执行步骤不变', async ({ page }) => {
  const title = '优化上下文窗口裁剪策略'
  const criteria = '按剩余预算裁剪，保证同一轮中的工具请求和返回结果配对。'
  const form = await openForm(page, title, criteria)
  await screenshot(page, 'create')
  const { dialog, created } = await submit(page, form)
  await expect(dialog.getByRole('heading', { name: title })).toBeVisible()
  await expect(dialog.getByText(criteria)).toBeVisible()
  await expect(dialog.getByText('暂无计量')).toBeVisible()
  await screenshot(page, 'detail')
  await page.setViewportSize({ width: 390, height: 844 })
  await centered(page, dialog)
  await screenshot(page, 'mobile')
  await page.setViewportSize({ width: 1440, height: 1000 })
  await dialog.getByText('执行记录 · 1 个步骤', { exact: true }).click()
  await expect(dialog.getByText('开发 · execute-1')).toBeVisible()
  await expect(dialog.getByText(created.session_id, { exact: false })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await page.reload()
  const card = page.getByRole('button', { name: 'AG-' + created.run_id + ' ' + title })
  await expect(card).toBeVisible()
  await screenshot(page, 'board')
  await card.click()
  await centered(page, dialog)
  await dialog.getByText('执行记录 · 1 个步骤', { exact: true }).click()
  await expect(dialog.getByText(created.session_id, { exact: false })).toBeVisible()
  await page.mouse.click(2, 2)
  await expect(dialog).toHaveCount(0)
  await expect(card).toBeFocused()
  expect(await page.evaluate(() => localStorage.length)).toBe(0)
})
test('以此新建读取后端验收条件，列表和组合筛选可用', async ({ page }) => {
  const title = '核对任务入库'
  const { created, dialog } = await submit(page, await openForm(page, title, '用真实数据库验证'))
  await dialog.getByText('关闭详情').click()
  await page.getByLabel('列表视图').click()
  await page.keyboard.press('/')
  await page.keyboard.type('AG-' + created.run_id)
  await expect(page.locator('article')).toHaveCount(1)
  await page.getByRole('button', { name: '筛选' }).click()
  await page.getByRole('combobox', { name: '任务类型' }).selectOption({ label: '优化' })
  await page.getByText('查看 1 个任务').click()
  await page.getByLabel('AG-' + created.run_id + ' 更多操作').click()
  await page.getByText('以此新建').click()
  await expect(page.getByLabel('验收条件')).toHaveValue('用真实数据库验证')
  await page.getByText('取消', { exact: true }).click()
})
test('手机端长详情留有四周间距，正文滚动时仍能关闭', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { dialog } = await submit(
    page,
    await openForm(page, '移动端任务', '工具返回结果不可拆分。'.repeat(70)),
  )
  await expect(dialog.getByText('关闭详情')).toBeInViewport()
  expect(await page.evaluate(() => document.body.scrollWidth)).toBeLessThanOrEqual(390)
  expect(
    await dialog.locator('.dialog-body').evaluate((el) => el.scrollHeight > el.clientHeight),
  ).toBe(true)
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(dialog).toHaveCount(0)
})

test('断网提交失败时保留输入，恢复连接后由后端受理', async ({ page, context }) => {
  const title = '验证断网后重试'
  const form = await openForm(page, title, '浏览器不能生成任务编号')
  await context.setOffline(true)
  try {
    await form.getByText('提交任务').click()
    await expect(form.getByRole('alert')).toBeVisible()
    await expect(form.getByLabel('任务标题')).toHaveValue(title)
    await expect(page.locator('article').filter({ hasText: title })).toHaveCount(0)
  } finally {
    await context.setOffline(false)
  }
  const { dialog } = await submit(page, form)
  await expect(dialog.getByRole('heading', { name: title })).toBeVisible()
})

test('只提交 Git 地址和分支，目录由 Worker 管理', async ({ page }) => {
  const form = await openForm(page, '自动创建草稿 PR', '覆盖成功和失败情况')
  const repo = form.getByLabel('Git 仓库地址')
  await expect(repo).toHaveValue(/^https:\/\/github\.com\//)
  await expect(form.getByLabel('项目路径')).toHaveCount(0)
  await repo.fill('/Users/me/private')
  await expect(form.getByText('提交任务')).toBeDisabled()
  await repo.fill('git@github.com:SynapseNetworkAI/agent-demo.git')
  const target = form.getByLabel('目标分支')
  await expect(form.getByText(/远端从 master 创建.*从 main 创建/)).toBeVisible()
  await target.fill('--mirror')
  await expect(form.getByText('提交任务')).toBeDisabled()
  await target.fill('release/next')
  const { dialog } = await submit(page, form)
  await expect(dialog).toContainText('git@github.com:SynapseNetworkAI/agent-demo.git')
  await expect(dialog).toContainText('release/next')
})

test('模型费用来自隔离任务库，按步骤核对部分用量，补价后原地更新', async ({ page }) => {
  const title = '优化工具调用的超时处理'
  const { created, dialog } = await submit(
    page, await openForm(page, title, '覆盖超时和重试场景，确保同一次调用的回执只处理一次。'),
  )
  const costs = dialog.getByRole('region', { name: '模型用量与费用' })
  await expect(costs).toContainText('暂无计量')
  await expect(costs).not.toContainText('CNY')
  await dialog.getByText('关闭详情').click()
  const meter = (...flags: string[]) => execFileSync(
    '../.venv/bin/python',
    ['-B', '-m', 'tests.meter_board_task', String(created.run_id), ...flags],
    { cwd: '../agent-workflow' },
  )
  meter()
  await page.getByRole('button', { name: `AG-${created.run_id} ${title}`, exact: true }).click()
  await expect(costs).toContainText('已知小计')
  await expect(costs).toContainText('1 条用量未计价')
  await expect(costs.locator('dd')).toHaveText(['0.01235404 CNY', '12,365', '2', '2 / 2', '1 / 2'])
  await expect(costs.getByLabel('用量采集完整度')).toHaveAttribute('value', '2')
  await expect(costs.getByLabel('计价完成度')).toHaveAttribute('value', '1')
  await expect(costs).not.toContainText('采集不完整')
  await costs.getByText('费用明细 · 2 个步骤').click()
  const rows = costs.getByRole('listitem')
  await expect(rows.first()).toContainText('开发')
  await expect(rows.first()).toContainText('0.01235404 CNY')
  await expect(rows.last()).toContainText('编写测试')
  await expect(rows.last()).toContainText('未计价')
  await expect(rows.last()).toContainText('采集 1 / 1')
  await expect(rows.last()).toContainText('计价 0 / 1')
  await centered(page, dialog)
  await dialog.locator('.dialog-body').evaluate((el) => el.scrollTop = 0)
  await screenshot(page, 'cost')
  await page.setViewportSize({ width: 390, height: 844 })
  await centered(page, dialog)
  await costs.evaluate((el) => el.scrollIntoView({ block: 'start' }))
  await dialog.locator('.dialog-body').evaluate((el) => el.scrollBy(0, -16))
  await expect(rows.last()).toBeInViewport()
  expect(await costs.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  await expect(dialog.getByText('关闭详情')).toBeInViewport()
  await screenshot(page, 'cost-mobile')
  meter('--price')
  // 没有触发任务迁移。等待真实的费用轮询，已展开的明细应保留展开状态。
  await expect(costs.locator('dd')).toHaveText(['0.01237308 CNY', '12,365', '2', '2 / 2', '2 / 2'], { timeout: 12000 })
  await expect(costs.getByLabel('计价完成度')).toHaveAttribute('value', '2')
  await expect(costs).not.toContainText('未计价')
  await expect(rows.last()).toContainText('完整估算')
  await expect(rows.last()).toBeVisible()
})

test('费用读取中断后可以单独重试，保留任务正文和执行记录', async ({ page, context }) => {
  await page.clock.install()
  const { dialog, created } = await submit(page, await openForm(page, '查询费用', '保留结果'))
  const costs = dialog.getByRole('region', { name: '模型用量与费用' })
  await expect(costs).toContainText('暂无计量')
  await context.setOffline(true)
  try {
    await page.clock.fastForward(8500)
    await expect(costs.getByRole('alert')).toContainText('无法连接任务服务')
    await expect(costs).not.toContainText('暂无计量')
    await expect(dialog.getByText('保留结果')).toBeVisible()
    await expect(dialog.getByText(/执行记录 ·/)).toBeVisible()
  } finally {
    await context.setOffline(false)
  }
  const read = page.waitForResponse((r) =>
    r.request().method() === 'GET' && r.url().endsWith(`/api/tasks/${created.run_id}/cost`))
  await costs.getByRole('button', { name: '重试' }).click()
  expect((await read).status()).toBe(200)
  await expect(costs).toContainText('暂无计量')
})
