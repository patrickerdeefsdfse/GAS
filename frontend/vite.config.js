import { defineConfig } from 'vite';

export default defineConfig({
  base: '/assets/',
  build: {
    // Supplier PCs include managed Chromium 86 installations.
    target: ['chrome86','edge86','firefox78','safari14'],
    outDir: '../static', emptyOutDir: false, assetsDir: 'bundle',
    rollupOptions: {output: {
      onlyExplicitManualChunks: true,
      manualChunks(id) {
        if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react-vendor';
      },
    }},
  }
});
