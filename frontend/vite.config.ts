import { readFileSync } from 'node:fs'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// base './': 빌드 결과(dist)를 어느 경로에 올려도 기록(records/)을 상대 경로로 읽는다
const { REROUTE_TLS_CERT: cert, REROUTE_TLS_KEY: key } = process.env

export default defineConfig({
  base: './', plugins: [react(), tailwindcss()],
  server: cert && key ? {
    host: '127.0.0.1', port: 5173, strictPort: true,
    https: { cert: readFileSync(cert), key: readFileSync(key) },
    proxy: { '/api/': { target: 'http://127.0.0.1:8000', rewrite: path => path.slice(4) } },
  } : undefined,
})
