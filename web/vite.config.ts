import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Builds into the Python package so the service can serve it (and the wheel ships it).
// `npm run dev` proxies API calls to a running service on :7341.
export default defineConfig({
  plugins: [react()],
  build: { outDir: '../src/semantic_map/web_dist', emptyOutDir: true },
  server: { proxy: { '/api': 'http://127.0.0.1:7341', '/mcp': 'http://127.0.0.1:7341' } },
})
