const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const { WeChatSetup, configureWeChat, connectionSteps } = require('./wechat.cjs');

const settings = ['BOXAGENT_WECHAT_ENABLED', 'BOXAGENT_WECHAT_APP', 'BOXAGENT_WECHAT_DB_ROOT',
  'BOXAGENT_WECHAT_KEY_MATERIAL', 'BOXAGENT_WECHAT_LLDB'];
const settingsChanging = new Set(['wechat-provision', 'wechat-download', 'wechat-prepare',
  'wechat-use-existing', 'wechat-account', 'wechat-current-account', 'wechat-capture', 'wechat-capture-selected',
  'wechat-enable', 'wechat-disable']);

function withDevWeChat(base, config) {
  if (!settings.some(name => Object.hasOwn(config, name))) return base;
  return {
    ...base,
    BOXAGENT_WECHAT_CONFIG_MANAGED: '1',
    ...Object.fromEntries(settings.map(name => [name, config[name] || ''])),
    BOXAGENT_WECHAT_ENABLED: config.BOXAGENT_WECHAT_ENABLED === '1' ? '1' : '0',
    BOXAGENT_WECHAT_KEYS: '',
  };
}

class DevWeChatRepair {
  constructor({ paths, credentials, broadcast, apply, pause, wechat }) {
    Object.assign(this, { paths, credentials, broadcast, apply, pause });
    this.progress = null;
    this.wechat = wechat || new WeChatSetup(paths, credentials, { progress: value => {
      this.progress = value;
      this.emit();
    } });
    this.abort = null;
    this.error = '';
    this.summary = {};
    this.applyPending = false;
    this.closed = false;
  }
  snapshot() {
    return { busy: Boolean(this.abort), error: this.error, progress: this.progress,
      credentials: this.summary, wechat: this.wechat.snapshot(), applyPending: this.applyPending };
  }
  emit() { if (!this.closed) this.broadcast(this.snapshot()); }
  async environment(base) {
    try { return withDevWeChat(base, await this.credentials.load()); }
    catch { return withDevWeChat(base, { BOXAGENT_WECHAT_ENABLED: '0' }); }
  }
  async request(method, params = {}) {
    if (method === 'snapshot') return this.snapshot();
    if (method === 'cancel') { this.abort?.abort(); return this.snapshot(); }
    if (this.abort || this.closed) throw Error('setup_busy');
    if (!connectionSteps.has(method) && !['wechat-refresh', 'wechat-apply'].includes(method))
      throw Error('invalid_setup_method');
    const controller = this.abort = new AbortController();
    const { signal } = controller;
    this.error = '';
    this.emit();
    let paused = false;
    try {
      if (method !== 'wechat-disable' && method !== 'wechat-apply') {
        try { await fs.access(this.paths.python, constants.X_OK); }
        catch { throw Error('wechat_runtime_unavailable'); }
      }
      if (method === 'wechat-refresh') {
        await this.wechat.refresh(await this.credentials.load(), signal);
      } else if (method !== 'wechat-apply') {
        if (['wechat-native', 'wechat-capture', 'wechat-capture-selected'].includes(method)) {
          await this.pause();
          paused = true;
        }
        signal.throwIfAborted();
        await configureWeChat(this.wechat, this.credentials, method, params, signal);
      }
    } catch (error) {
      this.error = signal.aborted ? 'cancelled' : error.message;
    } finally {
      if (!this.closed) {
        try {
          this.summary = await this.credentials.summary();
          if (paused || settingsChanging.has(method) || method === 'wechat-apply') {
            this.applyPending = true;
            await this.apply();
            this.applyPending = false;
          }
        } catch (error) { this.error ||= error.message; }
      }
      this.abort = null;
      this.progress = null;
      this.emit();
    }
    return this.snapshot();
  }
  close() { this.closed = true; this.abort?.abort(); }
}

module.exports = { DevWeChatRepair, withDevWeChat };
