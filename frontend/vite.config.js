import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The staff app runs at http://localhost:5173; /api goes to Django (runserver on :8000),
// so the session and CSRF cookies are same-origin.
const API = process.env.ITR_API ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true, proxy: { '/api': API } },
  preview: { port: 5173, strictPort: true, proxy: { '/api': API } },
})
