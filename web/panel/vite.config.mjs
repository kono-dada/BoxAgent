import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, searchForWorkspaceRoot } from 'vite';
import react from '@vitejs/plugin-react';

const rootDir = path.dirname(fileURLToPath(import.meta.url));
// React Refresh uses an inline preamble, and Vite updates styles and modules over WebSocket.
const hmrPolicy = {
  name: 'boxagent-dev-csp',
  apply: 'serve',
  transformIndexHtml(html, { server }) {
    const address = server?.httpServer?.address();
    const port = typeof address === 'object' && address ? address.port : 5173;
    return html.replace(/(http-equiv="Content-Security-Policy" content=")([^"]+)"/i,
      (_tag, prefix, policy) => {
        const directives = new Map(policy.split(';').map(rule => {
          const [name, ...values] = rule.trim().split(/ +/);
          return [name, values.join(' ')];
        }).filter(([name]) => name));
        directives.set('script-src', "'self' 'unsafe-inline'");
        directives.set('style-src', "'self' 'unsafe-inline'");
        directives.set('connect-src', `'self' ws://127.0.0.1:${port}`);
        const content = [...directives].map(([name, values]) => `${name} ${values}`).join('; ');
        return `${prefix}${content}"`;
      });
  },
};

export default defineConfig({
  base: './',
  plugins: [react(), hmrPolicy],
  server: {
    host: '127.0.0.1',
    fs: { allow: [rootDir, path.join(searchForWorkspaceRoot(rootDir), 'node_modules')] },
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
