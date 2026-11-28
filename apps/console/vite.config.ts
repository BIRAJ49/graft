import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
export default defineConfig({
  plugins: [react(), tailwind()],
  server: {
    host: '127.0.0.1',
    port: Number(process.env.GRAFT_CONSOLE_PORT ?? 5173),
    strictPort: true,
    proxy: Object.fromEntries(
      ['/v1', '/dev', '/healthz'].map((p) => [
        p,
        {
          target: process.env.GRAFT_API_ORIGIN ?? 'http://127.0.0.1:8000',
          changeOrigin: false,
        },
      ]),
    ),
  },
})
