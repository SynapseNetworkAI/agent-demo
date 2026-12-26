import { defineConfig } from '@playwright/test'
import { randomUUID } from 'node:crypto'

// 只共享本次测试的随机标识，Python 夹具仅能操作对应的临时库。
process.env.BOARD_TEST_ID ??= randomUUID()

const apiPort = 18170
const webPort = 18171
const origin = (port: number) => `http://127.0.0.1:${port}`

// 只连接本次启动的服务。禁止复用开发端口，避免向用户工作库写入浏览器测试任务。
export default defineConfig({
  testDir: './tests',
  workers: 1,
  use: { baseURL: origin(webPort), viewport: { width: 1440, height: 1000 } },
  webServer: [
    {
      command: `cd ../agent-workflow && ../.venv/bin/python -B -m tests.serve_task_api ${apiPort}`,
      url: origin(apiPort) + '/openapi.json',
      reuseExistingServer: false,
    },
    {
      command: `npm run dev -- --strictPort --port ${webPort}`,
      env: { AGENT_API_ORIGIN: origin(apiPort) },
      url: origin(webPort),
      reuseExistingServer: false,
    },
  ],
  expect: { timeout: 8000 },
})
