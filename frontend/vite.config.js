// Build settings for the DockerSentinel interface.
//
// `npm run build` writes the finished page straight into the Python package
// (sentinel/interface/static), which is what "sentinel gui" serves. Users who
// install DockerSentinel never need Node: they get these built files.
//
// `npm run dev` starts a hot-reloading dev server and forwards /api to a
// running "sentinel gui" (default port 8765; change it with SENTINEL_API).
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
