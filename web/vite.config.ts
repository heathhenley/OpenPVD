import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
	base: './',
	plugins: [react()],
	build: { chunkSizeWarningLimit: 1000 },
	server: { host: '127.0.0.1', allowedHosts: true },
	preview: { host: '127.0.0.1', allowedHosts: true },
})
