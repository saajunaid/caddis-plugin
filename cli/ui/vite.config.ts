import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';

const root = fileURLToPath(new URL('.', import.meta.url));

/** The font needs its licence beside it. A missing file fails the build. */
const fontLicence = (): Plugin => ({
  name: 'caddis-font-licence',
  generateBundle() {
    const source = readFileSync(new URL('./fonts-src/OFL-Archivo.txt', import.meta.url));
    this.emitFile({ type: 'asset', fileName: 'licenses/OFL-Archivo.txt', source });
  },
});

// The hub page. The CSP forbids inline script and style (R19), so the build must emit neither.
export default defineConfig({
  root,
  base: '/',
  publicDir: false,
  plugins: [react(), fontLicence()],
  build: {
    outDir: fileURLToPath(new URL('../dist/ui', import.meta.url)),
    emptyOutDir: true,
    assetsDir: 'assets',
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
    rollupOptions: {
      output: {
        assetFileNames: (a) => (a.names[0]?.endsWith('.woff2') ? 'fonts/[name]-[hash][extname]' : 'assets/[name]-[hash][extname]'),
      },
    },
  },
});
