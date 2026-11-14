import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { fileURLToPath, URL } from 'node:url';
import { buildInfo } from './buildInfo';

export default defineConfig({
  envDir: false,
  plugins: [react(), tailwindcss(), buildInfo()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  build: {
    outDir: '../dist',
    emptyOutDir: true,
    manifest: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const module = id.replaceAll('\\', '/');
          if (!module.includes('/node_modules/')) return;
          if (/\/node_modules\/zrender\//.test(module)) return 'vendor-zrender';
          if (/\/node_modules\/echarts\//.test(module)) return 'vendor-echarts';
          if (/\/node_modules\/leaflet\//.test(module)) return 'vendor-leaflet';
          if (/\/node_modules\/(react|react-dom|scheduler)\//.test(module)) return 'vendor-react';
          if (/\/node_modules\/(radix-ui|@radix-ui\/[^/]+|lucide-react)\//.test(module)) return 'vendor-ui';
          if (/\/node_modules\/(react-markdown|remark-gfm)\//.test(module)) return 'vendor-markdown';
          if (/\/node_modules\/ajv\//.test(module)) return 'vendor-validation';
        },
      },
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8080' },
      '/ws': { target: 'ws://127.0.0.1:8080', ws: true },
      '/static': { target: 'http://127.0.0.1:8080' },
    },
  },
});
