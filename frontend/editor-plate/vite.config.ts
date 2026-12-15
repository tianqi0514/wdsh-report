import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

/** Strip redundant legacy .woff and .ttf fallbacks from katex.min.css, keeping 100% offline .woff2 fonts */
function katexWoff2OnlyPlugin(): Plugin {
  return {
    name: 'katex-woff2-only',
    enforce: 'pre',
    transform(code, id) {
      if (id.includes('katex') && id.endsWith('.css')) {
        const cleaned = code.replace(
          /,url\(fonts\/[^)]+\.woff\)\s*format\("woff"\),url\(fonts\/[^)]+\.ttf\)\s*format\("truetype"\)/g,
          ''
        );
        return { code: cleaned, map: null };
      }
      return null;
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [katexWoff2OnlyPlugin(), react()],
  define: {
    'process.env.NODE_ENV': JSON.stringify('production'),
    'process.env': '{}',
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  build: {
    outDir: path.resolve(__dirname, '../assets'),
    emptyOutDir: false,
    sourcemap: false,
    cssCodeSplit: false,
    assetsInlineLimit: 8192,
    lib: {
      entry: path.resolve(__dirname, 'src/index.tsx'),
      name: 'PlateBlockBridge',
      formats: ['iife'],
      fileName: () => 'plate-editor.bundle.js',
    },
    rollupOptions: {
      output: {
        extend: false,
        inlineDynamicImports: true,
        assetFileNames: (assetInfo) => {
          const n = assetInfo.names?.[0] || assetInfo.name || '';
          if (n.endsWith('.css')) return 'plate-editor.bundle.css';
          return 'plate-assets/[name][extname]';
        },
      },
    },
  },
});
