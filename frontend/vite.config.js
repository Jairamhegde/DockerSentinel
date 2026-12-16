// `npm run build` writes the page into sentinel/interface/static (users never need Node).
// `npm run dev` runs a dev server that forwards /api to a running "sentinel gui" (port 8765, or SENTINEL_API).
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  base: './',
  build: {
    outDir: '../sentinel/interface/static',
    emptyOutDir: true,
  },
  server: {
    proxy: {
      '/api': process.env.SENTINEL_API || 'http://127.0.0.1:8765',
    },
  },
})
