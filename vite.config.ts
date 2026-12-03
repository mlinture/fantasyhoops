import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  // .env.local (git- and Vercel-ignored) holds FH_PROXY_SECRET, so local dev works against `serve --public` too.
  // Only the dev server reads it: no VITE_ prefix, so it never reaches the browser bundle.
  const env = loadEnv(mode, '.', 'FH_')
  // FH_AS_VISITOR: act as your browser on the hosted site, so local dev sees the same leagues.
  const signed = env.FH_PROXY_SECRET
    ? { 'x-fh-proxy-secret': env.FH_PROXY_SECRET, 'x-fh-client-ip': '127.0.0.1', ...(env.FH_AS_VISITOR ? { 'x-fh-as-visitor': env.FH_AS_VISITOR } : {}) }
    : undefined
  return {
    plugins: [react(), tailwindcss()],
    server: {
      // The FastAPI backend (cd backend && .venv/bin/python -m fh.cli serve [--public])
      proxy: { '/api': { target: 'http://127.0.0.1:8000', headers: signed } },
      // Only the frontend is watched. The backend writes its SQLite database (and journal files that appear and vanish on
      // every write), caches and logs inside this folder every few seconds; watching them made the page reload constantly.
      watch: {
        ignored: ['**/backend/**', '**/tools/**', '**/docs/**', '**/dist/**', '**/*.md', '**/*.db', '**/*.db-journal', '**/*.db-wal', '**/*.db-shm'],
      },
    },
  }
})
