import { defineConfig } from 'vite';

// The web app lives in web/, but can import from config/ (palette.json) at the repo root.
export default defineConfig({
  root: 'web',
  base: './', // relative paths, so it works on GitHub Pages under /<repo-name>/
  build: {
    outDir: '../dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500, // MapLibre alone is ~1 MB; that's expected
  },
  // Don't pre-bundle MapLibre: it would break the worker's relative URL in dev.
  optimizeDeps: { exclude: ['maplibre-gl'] },
  server: {
    port: 5173,
    host: true, // reachable from outside a dev container
  },
});
