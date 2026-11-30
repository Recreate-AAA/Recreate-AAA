import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

declare const process: { env: Record<string, string | undefined> }

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    // GBB_FRONTEND_PORT and GBB_PORT let a second checkout or session run its own pair of servers.
    port: Number(process.env.GBB_FRONTEND_PORT ?? 5173),
    proxy: {
      '/api': `http://127.0.0.1:${process.env.GBB_PORT ?? 8501}`,
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
  },
})
