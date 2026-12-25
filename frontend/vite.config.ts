import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

declare const process: { env: Record<string, string | undefined> }
const env: Record<string, string | undefined> = typeof process !== 'undefined' ? process.env : {}

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    // The API client uses a relative base (`/api/v1`) so that a built bundle works
    // on whatever origin served it. In dev, Vite serves the page on 5173 while the
    // isolated development API runs on 8012 (see scripts/run_local.py). Port 8000 is
    // the protected production baseline and must never be the dev proxy target.
    proxy: {
      '/api': { target: env.VITE_DEV_API_TARGET || 'http://127.0.0.1:8012', changeOrigin: true },
    },
  },
  build: {
    // Isolated E2E / experiment instances can build into their own directory
    // via FRONTEND_OUT_DIR so the running 8000 instance's frontend/dist is
    // never overwritten. Unset means the normal dist output.
    ...(env.FRONTEND_OUT_DIR ? { outDir: env.FRONTEND_OUT_DIR, emptyOutDir: true } : {}),
    // The UI is a single Ant Design workspace. Splitting the vendor libraries
    // out keeps the app chunk small and lets a rebuilt app reuse cached
    // dependencies instead of re-downloading a >1 MB bundle.
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          // Ant Design is by far the largest dependency; giving it its own chunk
          // is what actually shrinks the app bundle. Everything else stays in the
          // app chunk, because assigning react here produced an empty chunk: it is
          // already pulled in through antd's own imports.
          if (id.includes('antd') || id.includes('@ant-design')) return 'antd'
          if (id.includes('axios')) return 'http'
          return undefined
        },
      },
    },
    // The antd vendor chunk is legitimately large; the limit is set so that a
    // *new* oversized app chunk is still reported.
    chunkSizeWarningLimit: 1100,
  },
})
