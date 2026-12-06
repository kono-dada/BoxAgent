const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { resolveDevOrigin, createPageLoader } = require('../startup/renderer.cjs');

test('only a source launch can select a loopback HTTP renderer', () => {
  for (const address of ['127.0.0.1', '[::1]', 'localhost']) {
    const origin = `http://${address}:5173`;
    const env = { VITE_DEV_SERVER_URL: origin + '/' };
    assert.equal(resolveDevOrigin({ packaged: false, env }), origin);
    assert.equal(resolveDevOrigin({ packaged: true, env }), null);
  }
  for (const url of ['https://example.com', 'http://192.168.1.10:5173',
    'http://127.0.0.1/path', 'http://127.0.0.1/?query', 'http://127.0.0.1/#fragment',
    'http://name:secret@127.0.0.1', 'file:///index.html', 'invalid']) {
    assert.throws(() => resolveDevOrigin({ packaged: false, env: { VITE_DEV_SERVER_URL: url } }),
      /local HTTP Vite server/);
  }
});

test('normal launches load dist; Vite serves all panel and companion pages', () => {
  const root = path.resolve(__dirname, '..');
  const window = { loadFile: file => file, loadURL: url => url };
  const loadFile = createPageLoader(root);
  const loadURL = createPageLoader(root, 'http://127.0.0.1:5173');
  for (const page of ['index', 'setup', 'companion', 'pet', 'stage', 'tasks', 'tray-menu', 'game-dock']) {
    assert.equal(loadFile(window, page), path.join(root, 'dist', `${page}.html`));
    assert.equal(loadURL(window, page), `http://127.0.0.1:5173/${page}.html`);
  }
});
