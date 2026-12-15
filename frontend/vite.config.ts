import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// base './': 빌드 결과(dist)를 어느 경로에 올려도 기록(records/)을 상대 경로로 읽는다
export default defineConfig({ base: './', plugins: [react(), tailwindcss()] })
