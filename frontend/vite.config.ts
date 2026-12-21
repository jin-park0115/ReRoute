import { readFileSync } from 'node:fs'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// base './': 빌드 결과(dist)를 어느 경로에 올려도 기록(records/)을 상대 경로로 읽는다
const { REROUTE_TLS_CERT: cert, REROUTE_TLS_KEY: key } = process.env

// /api: 배포(Vercel rewrites)와 같이 화면과 같은 출처로 서버를 부른다. Gmail 세션 쿠키(HttpOnly)가 같은 출처에만 실린다
// 대상 서버는 REROUTE_API_PROXY(기본 로컬 8000). 배포 서버로 확인할 때는 https://reroute-api-gfza.onrender.com
const proxy = { '/api/': { target: process.env.REROUTE_API_PROXY ?? 'http://127.0.0.1:8000', changeOrigin: true, rewrite: (path: string) => path.slice(4) } }

export default defineConfig({
  base: './', plugins: [react(), tailwindcss()],
  server: cert && key ? {
    host: '127.0.0.1', port: 5173, strictPort: true,
    https: { cert: readFileSync(cert), key: readFileSync(key) }, proxy,
  } : { proxy },
})
