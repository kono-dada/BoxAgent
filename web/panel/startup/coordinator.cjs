const path = require('node:path');
const fs = require('node:fs/promises');
const { STEPS, defaults, readState, atomicWrite } = require('./store.cjs');
const { validateProviders, DEFAULT_DECISION_MODEL, PREVIEW_DECISION_MODEL } = require('./providers.cjs');
const { PackagedRuntime } = require('./runtime.cjs');
const { detectDesktopTools } = require('./desktop-tools.cjs');
const { WeChatSetup } = require('./wechat.cjs');

function canComplete(snapshot) {
  return snapshot.credentials?.dashscope === true && snapshot.credentials.deepseek === true &&
    Boolean(snapshot.credentials.workspace) && snapshot.credentials.provider === 'deepseek' &&
    ['core', 'memory', 'vision', 'engine', 'qwen', 'decision', 'task'].every(name => snapshot.capabilities[name]?.state === 'ready') &&
    (!snapshot.credentials.wechatEnabled || ['reading', 'listening'].every(name => snapshot.wechat?.[name]?.state === 'ready'));
}
class StartupCoordinator {
  constructor({ paths, credentials, permissions, ensureEngine, stopEngine, enterDesktop, broadcast, validate = validateProviders, runtime, wechat, detectTools = detectDesktopTools, permissionReviewIdentity = '' }) {
    Object.assign(this, { paths, credentials, permissions, ensureEngine, stopEngine, enterDesktop, broadcast, validate, detectTools });
    this.stateFile = path.join(paths.data, 'state/onboarding.json');
    this.state = defaults(); this.capabilities = {}; this.busy = false; this.error = ''; this.progress = null;
    this.mode = 'checking'; this.abort = new AbortController(); this.closed = false;
    this.permissionReviewIdentity = permissionReviewIdentity;
    this.permissionRepair = false;
    this.runtime = runtime || new PackagedRuntime(paths, { progress: value => {
      if (value.phase === 'ready') {
        const name = value.component === 'jev' ? 'memory' : value.component;
        this.capabilities[name] = { state: 'ready', code: '' };
      } else this.progress = value;
      this.emit();
    } });
    this.wechat = wechat || new WeChatSetup(paths, credentials, { progress: value => { this.progress = value; this.emit(); } });
    this.summary = { dashscope: false, deepseek: false, workspace: '', provider: 'deepseek' };
  }
  snapshot() {
    return { mode: this.mode, onboarding: this.state, credentials: this.summary, capabilities: this.capabilities,
      permissions: this.permissions.snapshot(), permissionRepair: this.permissionRepair,
      decisionPreviewMigrated: this.state.decisionVerificationPending === true,
      busy: this.busy, error: this.error, progress: this.progress,
      wechat: this.wechat.snapshot(),
      canComplete: canComplete({ capabilities: this.capabilities, credentials: this.summary, wechat: this.wechat.snapshot() }), packaged: this.paths.packaged };
  }
  emit() { if (!this.closed) this.broadcast(this.snapshot()); }
  async operation(action) {
    if (this.closed) throw Error('cancelled');
    if (this.busy) throw Error('setup_busy');
    this.busy = true; this.error = ''; this.abort = new AbortController(); this.emit();
    try { await action(this.abort.signal); }
    catch (error) { this.error = this.abort.signal.aborted ? 'cancelled' : error.message; }
    finally { this.busy = false; this.progress = null; this.emit(); }
    return this.snapshot();
  }
  async start() {
    return this.operation(async signal => {
      this.state = await readState(this.stateFile);
      const saved = await this.credentials.load();
      if (saved.BOXAGENT_DECISION_MODEL === PREVIEW_DECISION_MODEL) {
        this.state = { ...this.state, step: 'providers', decisionVerificationPending: true };
        await atomicWrite(this.stateFile, this.state);
        await this.credentials.save({ BOXAGENT_DECISION_MODEL: DEFAULT_DECISION_MODEL });
      }
      this.summary = await this.credentials.summary();
      // Load only bundled metadata here; no data access, launch or debugger attachment at startup.
      await this.wechat.manifest().catch(() => {});
      this.mode = this.state.completed ? 'repair' : 'needs_setup';
      const configured = this.summary.dashscope && this.summary.deepseek && this.summary.workspace && this.summary.provider === 'deepseek';
      if (this.state.completed && !configured) this.state = { ...this.state, step: 'providers' };
      const returning = this.state.completed && !this.state.decisionVerificationPending;
      const components = returning ? (this.paths.packaged ? ['core', 'embedding'] : ['core']) : undefined;
      await this.refreshLocal(signal, components);
      // Returning users check only the embedding receipt. A model load belongs
      // to installation and the Engine rather than the startup check.
      if (returning && configured && this.paths.packaged && this.capabilities.embedding?.state !== 'ready') {
        this.capabilities.memory = this.capabilities.embedding ?? { state: 'missing', code: 'embedding_missing' };
        this.state = { ...this.state, step: 'components' };
        await atomicWrite(this.stateFile, this.state);
        return;
      }
      // No API calls or permission requests until the user chooses to validate.
      if (returning && configured && this.capabilities.engine?.state === 'ready') {
        const permissions = this.permissions.snapshot();
        const missing = ['microphone', 'speech', 'screen', 'accessibility']
          .some(name => permissions[name] !== 'granted' && permissions[name] !== true);
        if (missing && this.permissionReviewIdentity && this.state.permissionReviewIdentity !== this.permissionReviewIdentity) {
          this.permissionRepair = true;
          this.state = { ...this.state, step: 'permissions' };
          await atomicWrite(this.stateFile, this.state);
        } else {
          this.mode = 'degraded'; await this.enterDesktop();
        }
      }
    });
  }
  async refreshLocal(signal, components) {
    await this.permissions.refresh?.();
    const config = await this.credentials.load();
    const tools = await this.detectTools(this.paths.root, config);
    const resolved = { ...config };
    if (tools.codex) resolved.BOXAGENT_CODEX_BIN = tools.codex;
    if (tools.client) resolved.BOXAGENT_COMPUTER_USE_CLIENT = tools.client;
    this.capabilities.app_server = { state: tools.codex ? 'ready' : 'missing', code: tools.codex ? '' : 'desktop_tools_missing' };
    this.capabilities.computer_use = { state: tools.client ? 'ready' : 'missing', code: tools.client ? '' : 'desktop_tools_missing' };
    this.capabilities.desktop = { state: tools.codex && tools.client ? 'ready' : 'missing', code: tools.codex && tools.client ? '' : 'desktop_tools_missing' };
    this.capabilities = { ...this.capabilities, ...await this.runtime.localStatus(config, signal, components) };
    if (signal.aborted) return;
    const embeddingUpgrade = (components?.includes('embedding') && this.capabilities.embedding?.state !== 'ready') ||
      this.capabilities.memory?.code === 'embedding_missing';
    if (this.capabilities.core?.state === 'ready' && !embeddingUpgrade) {
      try { await this.ensureEngine(this.runtime.environment(resolved)); this.capabilities.engine = { state: 'ready', code: '' }; }
      catch { this.capabilities.engine = { state: 'unavailable', code: 'engine_start_failed' }; }
    } else this.capabilities.engine = { state: 'missing', code: embeddingUpgrade ? 'embedding_missing' : 'core_missing' };
    if (!config.DASHSCOPE_API_KEY || !config.BOXAGENT_DASHSCOPE_WORKSPACE_ID)
      this.capabilities.qwen = { state: 'missing', code: 'qwen_configuration_missing' };
    this.summary = await this.credentials.summary();
    this.emit();
  }
  async request(method, params = {}) {
    if (method === 'snapshot') return this.snapshot();
    if (method === 'cancel') { this.abort.abort(); return this.snapshot(); }
    return this.operation(async signal => {
      if (method === 'step') {
        if (!STEPS.includes(params.step)) throw Error('invalid_step');
        this.state = { ...this.state, step: params.step }; await atomicWrite(this.stateFile, this.state);
      } else if (method === 'save') {
        if (Object.keys(params).some(key => key.startsWith('BOXAGENT_WECHAT_'))) throw Error('invalid_configuration');
        await this.credentials.save(params);
        if (Object.keys(params).length === 1 && Object.hasOwn(params, 'BOXAGENT_EMBEDDING_KEEP_MULTIMODAL')) {
          await this.refreshLocal(signal, ['memory']);
          return;
        }
        this.capabilities.qwen = { state: 'checking', code: 'validation_required' };
        this.capabilities.task = { state: 'checking', code: 'validation_required' };
        this.capabilities.decision = { state: 'checking', code: 'validation_required' };
        this.summary = await this.credentials.summary();
        await this.stopEngine();
        this.capabilities.engine = { state: 'missing', code: 'restart_required' };
      } else if (method === 'validate') {
        const config = await this.credentials.load();
        this.capabilities = { ...this.capabilities, ...await this.validate(this.runtime.environment(config), { signal }) };
      } else if (method === 'install') {
        if (!this.paths.packaged) throw Error('development_install_required');
        await this.stopEngine();
        const config = await this.credentials.load();
        await this.runtime.install(config, signal);
        await this.refreshLocal(signal);
      } else if (method === 'refresh') {
        await this.refreshLocal(signal);
      } else if (method === 'refresh-permissions') {
        await this.permissions.refresh?.();
      } else if (method === 'repair-permissions') {
        this.permissionRepair = this.state.completed;
        this.mode = 'repair';
        this.state = { ...this.state, step: 'permissions' };
        await this.permissions.refresh?.();
        await atomicWrite(this.stateFile, this.state);
      } else if (method === 'finish-permission-review') {
        if (!this.state.completed || !this.permissionRepair) throw Error('invalid_setup_method');
        await this.permissions.refresh?.();
        await this.enterDesktop();
        this.state = { ...this.state, step: 'ready',
          ...(this.permissionReviewIdentity ? { permissionReviewIdentity: this.permissionReviewIdentity } : {}) };
        await atomicWrite(this.stateFile, this.state);
        this.permissionRepair = false;
        this.mode = 'degraded';
      } else if (method.startsWith('wechat-')) {
        if (!['wechat-disable', 'wechat-account'].includes(method)) {
          const checks = await this.runtime.localStatus(await this.credentials.load(), signal, ['core']);
          this.capabilities = { ...this.capabilities, ...checks };
          signal.throwIfAborted();
          if (checks.core?.state !== 'ready') throw Error('wechat_runtime_unavailable');
        }
        await this.stopEngine();
        this.capabilities.engine = { state: 'missing', code: 'restart_required' };
        try {
        if (method === 'wechat-prepare') await this.wechat.prepare(params.source || '/Applications/WeChat.app', signal);
        else if (method === 'wechat-provision') await this.wechat.provision(signal);
        else if (method === 'wechat-download') await this.wechat.download(signal);
        else if (method === 'wechat-capture') await this.wechat.capture(signal);
        else if (method === 'wechat-check') await this.wechat.verify(signal);
        else if (method === 'wechat-native') await this.wechat.verify(signal, true);
        else if (method === 'wechat-account') {
          await this.credentials.save({ BOXAGENT_WECHAT_DB_ROOT: params.root, BOXAGENT_WECHAT_KEY_MATERIAL: '', BOXAGENT_WECHAT_ENABLED: '0' });
        } else if (method === 'wechat-enable') {
          await this.wechat.verify(signal);
          const checks = this.wechat.snapshot();
          if (!['reading', 'listening'].every(name => checks[name]?.state === 'ready')) throw Error('wechat_validation_failed');
          signal.throwIfAborted();
          await this.credentials.save({ BOXAGENT_WECHAT_ENABLED: '1' });
        } else if (method === 'wechat-disable') {
          await this.credentials.save({ BOXAGENT_WECHAT_ENABLED: '0' });
        } else throw Error('invalid_setup_method');
        } finally {
          // A failed optional connector or a cancelled capture must not leave
          // the user's conversation service stopped. No deep model reload here.
          this.summary = await this.credentials.summary();
          if (!this.closed) await this.refreshLocal(new AbortController().signal, ['core']);
        }
      } else if (method === 'permission') {
        await this.permissions.request(params.permission);
      } else if (method === 'complete') {
        await this.refreshLocal(signal);
        const config = await this.credentials.load();
        if (this.summary.wechatEnabled) await this.wechat.refresh(config, signal, { deep: true });
        this.capabilities = { ...this.capabilities, ...await this.validate(this.runtime.environment(config), { signal }) };
        if (signal.aborted || !canComplete({ capabilities: this.capabilities, credentials: this.summary, wechat: this.wechat.snapshot() })) throw Error('capabilities_not_ready');
        // Persist completion only after the desktop itself successfully opens.
        await this.enterDesktop();
        this.state = { ...this.state, completed: true, step: 'ready', completedAt: new Date().toISOString(),
          decisionVerificationPending: false,
          ...(this.permissionReviewIdentity ? { permissionReviewIdentity: this.permissionReviewIdentity } : {}) };
        await atomicWrite(this.stateFile, this.state);
        this.mode = this.capabilities.task?.state === 'ready' && this.capabilities.desktop?.state === 'ready' ? 'ready' : 'degraded';
      } else if (method === 'repair') {
        this.mode = 'repair';
      } else if (method === 'open-logs') {
        await fs.mkdir(path.join(this.paths.data, 'logs'), { recursive: true });
      } else throw Error('invalid_setup_method');
    });
  }
  close() { this.closed = true; this.abort.abort(); this.permissions.close?.(); }
}
module.exports = { StartupCoordinator, canComplete };
