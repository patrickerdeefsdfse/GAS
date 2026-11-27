import { defineConfig } from 'vite';

export default defineConfig({
  base: '/assets/',
  build: { outDir: '../static', emptyOutDir: true, assetsDir: 'bundle' }
});
