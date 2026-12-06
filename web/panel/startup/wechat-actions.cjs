const fs = require('node:fs/promises');
const path = require('node:path');
const { run } = require('./process.cjs');
const { connectionSteps } = require('./wechat.cjs');

const pickers = new Set(['wechat-choose-client', 'wechat-choose-existing', 'wechat-choose-account']);
const directActions = new Set([...connectionSteps].filter(
  method => !['wechat-prepare', 'wechat-use-existing', 'wechat-account'].includes(method),
));

// Never accept an app or account path directly from the renderer.
async function wechatAction({ method, app, dialog, window, busy }) {
  if (directActions.has(method) || ['wechat-refresh', 'wechat-apply'].includes(method))
    return { method, params: {} };
  if (!pickers.has(method) && method !== 'wechat-developer-tools') throw Error('invalid_setup_method');
  if (busy) throw Error('setup_busy');
  if (method === 'wechat-developer-tools') {
    await run('/usr/bin/xcode-select', ['--install'], { timeout: 20000 });
    return null;
  }
  const home = app.getPath('home');
  const account = method === 'wechat-choose-account';
  const existing = method === 'wechat-choose-existing';
  const selection = await dialog.showOpenDialog(window, account ? {
    title: '选择微信副本的 db_storage 文件夹',
    defaultPath: path.join(home, 'Library/Containers/com.tencent.xinWeChatBoxAgent/Data/Documents/xwechat_files'),
    properties: ['openDirectory'],
  } : {
    title: existing ? '选择 BoxAgent 微信副本' : '选择微信 4.1.15（build 270115）',
    defaultPath: existing ? path.join(home, 'Applications/WeChat-4.1.15-BoxAgent.app') : '/Applications/WeChat.app',
    properties: ['openFile'],
    filters: [{ name: '微信应用或安装包', extensions: existing ? ['app'] : ['app', 'dmg'] }],
  });
  if (selection.canceled || selection.filePaths.length !== 1) return null;
  const selected = await fs.realpath(selection.filePaths[0]);
  if (account && path.basename(selected) !== 'db_storage') throw Error('wechat_choose_account');
  if (account) return { method: 'wechat-account', params: { root: selected } };
  if (existing) return { method: 'wechat-use-existing', params: { app: selected } };
  return { method: 'wechat-prepare', params: { source: selected } };
}

module.exports = { wechatAction };
