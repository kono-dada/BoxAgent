import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const localThree = path.join(rootDir, 'node_modules/three');
const workspaceThree = path.resolve(rootDir, '../vrm/node_modules/three');
const threeRoot = fs.existsSync(localThree) ? localThree : workspaceThree;

export default defineConfig({
  base: './',
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^three\/addons\/(.*)$/, replacement: path.join(threeRoot, 'examples/jsm/$1') },
      { find: /^three$/, replacement: threeRoot },
    ],
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      input: ['index.html', 'setup.html', 'companion.html', 'pet.html', 'stage.html', 'tasks.html', 'tray-menu.html', 'camera.html', 'game-dock.html'],
      output: {
        manualChunks: {
          three: [
            'three',
            'three/addons/controls/OrbitControls.js',
            'three/addons/postprocessing/EffectComposer.js',
            'three/addons/postprocessing/RenderPass.js',
            'three/addons/postprocessing/UnrealBloomPass.js',
            'three/addons/postprocessing/OutputPass.js',
          ],
          react: ['react', 'react-dom'],
        },
      },
    },
  },
});
