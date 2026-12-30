import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 业务请求走同源代理。后端地址只在 Vite 进程中读取，浏览器不持有服务端凭据。
const proxy = {
  '/api/tasks': { target: process.env.AGENT_API_ORIGIN || 'http://127.0.0.1:8000' },
}
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173, cors: false, proxy },
  preview: { host: '127.0.0.1', port: 4173, cors: false, proxy },
})
