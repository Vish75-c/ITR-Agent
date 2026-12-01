import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The portal runs at http://localhost:8300; /api is forwarded to the Flask API,
// so the browser sees a single origin and a single session cookie.
// TAXDESK_PORT / TAXDESK_API let a second copy run side by side (e.g. :8310 -> :8311).
const API = process.env.TAXDESK_API ?? 'http://127.0.0.1:8301'
const PORT = Number(process.env.TAXDESK_PORT ?? 8300)

export default defineConfig({
  plugins: [react()],
  server: { port: PORT, strictPort: true, proxy: { '/api': API } },
  preview: { port: PORT, strictPort: true, proxy: { '/api': API } },
})
