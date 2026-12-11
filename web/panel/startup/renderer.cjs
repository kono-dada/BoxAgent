const path = require('node:path');

function resolveDevOrigin({ packaged, env = process.env }) {
  const value = env.VITE_DEV_SERVER_URL?.trim();
  if (packaged || !value) return null;
  let url;
  try { url = new URL(value); }
  catch { throw Error('VITE_DEV_SERVER_URL must point to a local HTTP Vite server'); }
  if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
    || url.username || url.password || url.pathname !== '/' || url.search || url.hash)
    throw Error('VITE_DEV_SERVER_URL must point to a local HTTP Vite server');
  return url.origin;
}

function createPageLoader(panelRoot, devOrigin = null) {
  return (window, page) => devOrigin
    ? window.loadURL(new URL(`${page}.html`, devOrigin).href)
    : window.loadFile(path.join(panelRoot, 'dist', `${page}.html`));
}

module.exports = { createPageLoader, resolveDevOrigin };
