import { defineConfig } from 'vite';

export default defineConfig({
  base: '/assets/',
  build: {
    outDir: '../static', emptyOutDir: false, assetsDir: 'bundle',
    rollupOptions: {output: {
      onlyExplicitManualChunks: true,
      manualChunks(id) {
        if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react-vendor';
      },
    }},
  }
});
