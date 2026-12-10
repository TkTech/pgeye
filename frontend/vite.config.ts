import { defineConfig, loadEnv, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

function umami(mode: string): Plugin {
  const env = loadEnv(mode, path.resolve(__dirname, '..'), 'PGEYE_UMAMI_SITE_ID');
  const siteId = env.PGEYE_UMAMI_SITE_ID?.trim();
  return {
    name: 'umami',
    transformIndexHtml(_, context) {
      if (!siteId || context.originalUrl?.split('?')[0]?.replace(/\/$/, '') === '/app/query-lab') return [];
      return [{
        tag: 'script',
        attrs: {
          defer: true,
          src: '/static/vendor/umami/script.js',
          'data-host-url': 'https://gateway.umami.is',
          'data-website-id': siteId,
          'data-auto-track': 'false',
        },
      }];
    },
  };
}

export default defineConfig(({ command, mode }) => ({
  base: command === 'build' ? '/static/spa/' : '/app/',
  plugins: [react(), umami(mode)],
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') },
  },
  build: {
    outDir: path.resolve(__dirname, '../config/static/spa'),
    emptyOutDir: true,
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        entryFileNames: 'assets/index.js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: (info) =>
          info.name && info.name.endsWith('.css')
            ? 'assets/index.css'
            : 'assets/[name]-[hash][extname]',
      },
    },
  },
  server: {
    host: true,
    port: 5173,
    fs: { allow: ['..'] },
    proxy: {
      ...Object.fromEntries(
        ['/_allauth', '/accounts'].map((route) => [
          route,
          {
            target: process.env.PGEYE_PROXY_TARGET || 'http://localhost:8000',
            changeOrigin: false,
          },
        ]),
      ),
      ...Object.fromEntries(
      [
        '/api',
        '/healthz',
        '/admin',
        '/static',
        '^/$', // marketing landing
        '/pricing',
        '/privacy',
        '/terms',
        '/about',
        '/login',
        '/signup',
        '/forgot',
        '/reset',
        '/verify-email',
        '/accept-invite',
        '/profile',
      ].map((route) => [
        route,
        { target: process.env.PGEYE_PROXY_TARGET || 'http://localhost:8000', changeOrigin: true },
      ]),
      ),
    },
  },
}));
