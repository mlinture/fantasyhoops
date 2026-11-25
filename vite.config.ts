import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // The FastAPI backend (cd backend && .venv/bin/python -m fh.cli serve)
    proxy: { '/api': 'http://127.0.0.1:8000' },
    // Only the frontend is watched. The backend writes its SQLite database (and journal files that appear and vanish on
    // every write), caches and logs inside this folder every few seconds; watching them made the page reload constantly.
    watch: {
      ignored: ['**/backend/**', '**/tools/**', '**/docs/**', '**/dist/**', '**/*.md', '**/*.db', '**/*.db-journal', '**/*.db-wal', '**/*.db-shm'],
    },
  },
})
