const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { resolvePaths } = require('../startup/paths.cjs');
const { PackagedRuntime } = require('../startup/runtime.cjs');
const { CredentialStore } = require('../startup/credentials.cjs');
const { readState, atomicWrite } = require('../startup/store.cjs');
const { StartupCoordinator } = require('../startup/coordinator.cjs');
const { validateProviders } = require('../startup/providers.cjs');
const { permissionIdentity } = require('../startup/permission-identity.cjs');

const encryption = { isEncryptionAvailable: () => true, encryptString: value => Buffer.from(value.split('').reverse().join('')),
  decryptString: value => value.toString().split('').reverse().join('') };
async function fixture(t) {
  const data = await fs.mkdtemp(path.join(os.tmpdir(), 'boxagent-setup-'));
  t.after(() => fs.rm(data, { recursive: true, force: true }));
  return { data, credentials: new CredentialStore(path.join(data, 'credentials.json'), encryption) };
}

test('permission review identity follows the designated code requirement, not the display name', () => {
  const identity = hash => permissionIdentity('/fixture/BoxAgent.app/Contents/MacOS/BoxAgent', '0.1.2', {
    platform: 'darwin', execute: () => ({ status: 0, stdout: '', stderr: `# designated => cdhash H"${hash}"\n` }),
  });
  assert.match(identity('old'), /^[a-f0-9]{64}$/);
  assert.notEqual(identity('old'), identity('new'));
  assert.equal(permissionIdentity('/unused', '0.1.2', { platform: 'win32', execute: () => assert.fail('codesign on Windows') }), '');
});

test('upgraded completed users review missing permissions without repeating keys, models or WeChat setup', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'qwen', DEEPSEEK_API_KEY: 'task',
    BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test', BOXAGENT_TASK_PROVIDER: 'deepseek' });
  const current = 'a'.repeat(64), next = 'b'.repeat(64);
  const checked = [];
  let entered = 0, validations = 0;
  const options = {
    paths: { data, root: data, packaged: true }, credentials,
    permissionReviewIdentity: current,
    permissions: { snapshot: () => ({ microphone: 'not-determined', speech: 'denied', screen: 'denied', accessibility: false }), refresh: async () => {} },
    runtime: { localStatus: async (_config, _signal, names) => { checked.push(names); return { embedding: { state: 'ready', code: '' }, core: { state: 'ready', code: '' } }; }, environment: value => value },
    detectTools: async () => ({}), wechat: { snapshot: () => ({}), manifest: async () => {} },
    ensureEngine: async () => {}, enterDesktop: async () => { entered++; }, broadcast() {},
    validate: async () => { validations++; throw Error('must not call cloud validation'); },
  };
  const first = new StartupCoordinator(options);
  const saved = { version: 1, completed: true, step: 'ready', completedAt: '2026-11-18T00:00:00Z' };
  await atomicWrite(first.stateFile, saved);
  const review = await first.start();
  assert.equal(review.onboarding.completed, true);
  assert.equal(review.onboarding.step, 'permissions');
  assert.equal(review.permissionRepair, true);
  assert.equal(entered, 0, 'no silent entry with invalidated permissions');
  assert.deepEqual(checked, [['core', 'embedding']]);
  const finished = await first.request('finish-permission-review');
  assert.equal(finished.error, '');
  assert.equal(entered, 1);
  assert.equal(validations, 0);
  assert.equal(finished.permissions.screen, 'denied', 'deferral must not fabricate a grant');
  assert.equal(finished.onboarding.completedAt, saved.completedAt);
  assert.equal((await readState(first.stateFile)).permissionReviewIdentity, current);
  const reopened = new StartupCoordinator(options);
  assert.equal((await reopened.start()).permissionRepair, false, 'explicit deferral survives restart of the same build');
  assert.equal(entered, 2);
  const upgraded = new StartupCoordinator({ ...options, permissionReviewIdentity: next });
  assert.equal((await upgraded.start()).permissionRepair, true, 'a changed identity is checked again');
  assert.equal(entered, 2);
  assert.equal((await credentials.summary()).deepseek, true);
});

test('a completed app with effective permissions resumes directly and a fresh install cannot bypass setup', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'qwen', DEEPSEEK_API_KEY: 'task', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test', BOXAGENT_TASK_PROVIDER: 'deepseek' });
  let entered = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissionReviewIdentity: 'a'.repeat(64), permissions: { snapshot: () => ({ microphone: 'granted', speech: 'granted', screen: 'granted', accessibility: true }) },
    runtime: { localStatus: async () => ({ embedding: { state: 'ready', code: '' }, core: { state: 'ready', code: '' } }), environment: value => value },
    detectTools: async () => ({}), wechat: { snapshot: () => ({}), manifest: async () => {} },
    ensureEngine: async () => {}, enterDesktop: async () => { entered++; }, broadcast() {} });
  assert.equal((await coordinator.request('finish-permission-review')).error, 'invalid_setup_method');
  await atomicWrite(coordinator.stateFile, { version: 1, completed: true, step: 'ready', completedAt: null });
  assert.equal((await coordinator.start()).permissionRepair, false);
  assert.equal(entered, 1);
});
test('published paths do not depend on source or inherit .runtime user storage', () => {
  const paths = resolvePaths({ packaged: true, resources: '/Applications/Box Agent.app/Contents/Resources', appData: '/Users/example/Library/Application Support', env: {} });
  assert.equal(paths.data, '/Users/example/Library/Application Support/BoxAgent');
  assert.equal(paths.python, '/Users/example/Library/Application Support/BoxAgent/runtimes/core/bin/python3');
  assert.equal(paths.root, '/Applications/Box Agent.app/Contents/Resources/boxagent');
});
test('permission refresh does not unlock credentials or initialize model runtimes', async t => {
  const { data } = await fixture(t);
  let refreshes = 0;
  const coordinator = new StartupCoordinator({ paths: { data },
    credentials: { load() { throw Error('must not unlock'); } },
    permissions: { snapshot: () => ({ speech: refreshes ? 'granted' : 'not-determined' }),
      refresh: async () => { refreshes++; } }, runtime: {}, wechat: { snapshot: () => ({}) },
    broadcast() {},
  });
  const result = await coordinator.request('refresh-permissions');
  assert.equal(result.error, '');
  assert.equal(result.permissions.speech, 'granted');
  assert.equal(refreshes, 1);
});
test('keys are encrypted, never exposed by summary, replaceable and deletable', async t => {
  const { credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'sk-original-secret', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test-workspace' });
  const raw = await fs.readFile(credentials.file, 'utf8');
  assert.ok(!raw.includes('sk-original-secret'));
  assert.ok(!JSON.stringify(await credentials.summary()).includes('sk-original-secret'));
  assert.equal((await credentials.load()).DASHSCOPE_API_KEY, 'sk-original-secret');
  await credentials.save({ DASHSCOPE_API_KEY: 'sk-replacement' });
  assert.equal((await credentials.load()).DASHSCOPE_API_KEY, 'sk-replacement');
  await credentials.save({ DASHSCOPE_API_KEY: '' });
  assert.equal((await credentials.summary()).dashscope, false);
});

test('repeated startup reads reuse unlocked credentials, while file changes invalidate the cache', async t => {
  const { data } = await fixture(t);
  let decryptions = 0;
  const store = new CredentialStore(path.join(data, 'cache-credentials.json'), {
    ...encryption, decryptString: value => { decryptions++; return encryption.decryptString(value); },
  });
  await store.save({ DASHSCOPE_API_KEY: 'test-original' });
  await Promise.all([store.load(), store.summary(), store.load()]);
  assert.equal(decryptions, 1);
  const copy = await store.load();
  copy.DASHSCOPE_API_KEY = 'caller-mutated';
  assert.equal((await store.load()).DASHSCOPE_API_KEY, 'test-original');
  await store.save({ DASHSCOPE_API_KEY: 'test-replacement' });
  assert.equal((await store.load()).DASHSCOPE_API_KEY, 'test-replacement');
  assert.equal(decryptions, 2);
});
test('locked storage and corrupt state preserve existing files', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'sk-key' });
  const before = await fs.readFile(credentials.file, 'utf8');
  const locked = new CredentialStore(credentials.file, { ...encryption, isEncryptionAvailable: () => false });
  await assert.rejects(locked.save({ DASHSCOPE_API_KEY: '' }), /credential_store_locked/);
  assert.equal(await fs.readFile(credentials.file, 'utf8'), before);
  const state = path.join(data, 'onboarding.json');
  await fs.writeFile(state, '{broken');
  await assert.rejects(readState(state), /configuration_unreadable/);
  assert.equal(await fs.readFile(state, 'utf8'), '{broken');
});

test('WeChat notify-all preference persists and rejects invalid values', async t => {
  const { credentials } = await fixture(t);
  await credentials.save({ BOXAGENT_WECHAT_NOTIFY_ALL: '1' });
  assert.equal((await credentials.load()).BOXAGENT_WECHAT_NOTIFY_ALL, '1');
  await assert.rejects(credentials.save({ BOXAGENT_WECHAT_NOTIFY_ALL: 'yes' }), /invalid_configuration/);
  assert.equal((await credentials.load()).BOXAGENT_WECHAT_NOTIFY_ALL, '1');
});
test('concurrent key updates are serialized and invalid workspace is rejected', async t => {
  const { credentials } = await fixture(t);
  await Promise.all([credentials.save({ DASHSCOPE_API_KEY: 'qwen' }), credentials.save({ DEEPSEEK_API_KEY: 'deepseek' })]);
  assert.equal((await credentials.load()).DASHSCOPE_API_KEY, 'qwen');
  await assert.rejects(credentials.save({ BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'wrong/path' }), /invalid_workspace/);
  assert.equal((await credentials.load()).DEEPSEEK_API_KEY, 'deepseek');
});
test('real provider response structure is required; errors never leak keys or body', async () => {
  const config = { DASHSCOPE_API_KEY: 'sk-secret', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test', DEEPSEEK_API_KEY: 'sk-task' };
  const result = await validateProviders(config, { fetcher: async () => ({ ok: false, status: 401, json: async () => ({ message: 'sk-secret' }) }) });
  assert.equal(result.qwen.state, 'invalid');
  assert.ok(!JSON.stringify(result).includes('sk-secret'));
  const malformed = await validateProviders(config, { fetcher: async () => ({ ok: true, json: async () => ({}) }) });
  assert.notEqual(malformed.qwen.state, 'ready');
  const valid = await validateProviders(config, { fetcher: async url => ({ ok: true, json: async () => url.includes('webrtc') ? { aoqTokenForClient: 'temporary', sid: 'session' } : { data: [] } }) });
  assert.equal(valid.qwen.state, 'ready');
  assert.ok(!JSON.stringify(valid).includes('temporary'));
});
test('Bailian probes voice and stable memory decisions on the same configured region', async () => {
  const config = { DASHSCOPE_API_KEY: 'fixture-key', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test-space',
    BOXAGENT_DASHSCOPE_REGION: 'ap-southeast-1', DEEPSEEK_API_KEY: 'fixture-task-key' };
  const urls = [];
  const result = await validateProviders(config, { fetcher: async (url, options) => {
    urls.push(url);
    if (url.includes('systemone')) {
      assert.equal(options.method, 'POST');
      assert.equal(options.headers.Authorization, 'Bearer fixture-key');
      assert.equal(options.redirect, 'error');
      const payload = JSON.parse(options.body);
      assert.equal(payload.model, 'decision-model');
      assert.equal(Object.keys(payload.questions).length, 1);
      assert.equal(payload.questions.probe.type, 'noul');
      assert.equal(typeof payload.state, 'string');
      return Response.json({ answers: { probe: { type: 'noul', noul: 0 } } });
    }
    if (url.includes('webrtc')) return Response.json({ aoqTokenForClient: 'temporary', sid: 'session' });
    return Response.json({ data: [] });
  } });
  assert.equal(result.qwen.state, 'ready');
  assert.equal(result.decision.state, 'ready');
  assert.equal(result.task.state, 'ready');
  assert.deepEqual(urls.sort(), [
    'https://api.deepseek.com/models',
    'https://test-space.ap-southeast-1.maas.aliyuncs.com/api/v1/webrtc/realtime?model=qwen3.8-omni-flash-realtime',
    'https://test-space.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/systemone',
  ]);
});

test('decision failures keep voice ready and expose only actionable status codes', async t => {
  const config = { DASHSCOPE_API_KEY: 'fixture-key', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' };
  const cases = [
    [401, {}, 'invalid', 'decision_auth_or_entitlement_failed'],
    [403, {}, 'invalid', 'decision_auth_or_entitlement_failed'],
    [400, { error: { code: 'Arrearage' } }, 'invalid', 'decision_auth_or_entitlement_failed'],
    [404, {}, 'invalid', 'decision_model_unavailable'],
    [400, { code: 'ModelNotFound' }, 'invalid', 'decision_model_unavailable'],
    [429, {}, 'unavailable', 'decision_network_failed'],
    [503, {}, 'unavailable', 'decision_network_failed'],
    [0, {}, 'unavailable', 'decision_network_failed'],
    [200, { answers: { probe: { type: 'noul', noul: 1.001 } } }, 'invalid', 'decision_response_invalid'],
    [200, { answers: { probe: { type: 'noul', noul: '0.9' } } }, 'invalid', 'decision_response_invalid'],
    [200, { answers: { probe: { type: 'choice', noul: 0.9 } } }, 'invalid', 'decision_response_invalid'],
  ];
  for (const [status, body, state, code] of cases) {
    await t.test(`${status} ${code}`, async () => {
      const result = await validateProviders(config, { fetcher: async url => {
        if (url.includes('webrtc')) return Response.json({ aoqTokenForClient: 'temporary', sid: 'session' });
        if (!status) throw Error('private provider timeout fixture-key');
        return Response.json({ ...body, message: 'private provider message fixture-key' }, { status });
      } });
      assert.equal(result.qwen.state, 'ready');
      assert.deepEqual(result.decision, { state, code });
      assert.doesNotMatch(JSON.stringify(result), /private|fixture-key/);
    });
  }
});

test('legacy packaged preview config migrates with a notice and waits for an explicit verification', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'key', DEEPSEEK_API_KEY: 'task-key',
    BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test', BOXAGENT_DASHSCOPE_REGION: 'ap-southeast-1',
    BOXAGENT_DECISION_MODEL: 'decision-model-preview' });
  const ready = { state: 'ready', code: '' };
  const readyComponents = { core: ready, memory: ready, vision: ready };
  const runtimeEnvironments = [];
  let validated = 0, opened = 0, decision = { state: 'invalid', code: 'decision_auth_or_entitlement_failed' };
  const options = {
    paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) },
    runtime: { localStatus: async () => readyComponents, environment: config => config },
    ensureEngine: async env => runtimeEnvironments.push(env),
    enterDesktop: async () => { opened++; }, broadcast() {},
    validate: async config => {
      validated++;
      assert.equal(config.BOXAGENT_DECISION_MODEL, 'decision-model');
      assert.equal(config.BOXAGENT_DASHSCOPE_REGION, 'ap-southeast-1');
      return { qwen: ready, decision, task: ready };
    },
  };
  const coordinator = new StartupCoordinator(options);
  const completedAt = '2026-11-18T00:00:00Z';
  await atomicWrite(coordinator.stateFile, { version: 1, completed: true, step: 'ready', completedAt });
  const start = await coordinator.start();
  assert.equal(start.mode, 'repair');
  assert.equal(start.onboarding.step, 'providers');
  assert.equal(start.onboarding.completedAt, completedAt);
  assert.equal(start.decisionPreviewMigrated, true);
  assert.equal(validated, 0);
  assert.equal(opened, 0);
  assert.equal(runtimeEnvironments[0].BOXAGENT_DECISION_MODEL, 'decision-model');
  assert.equal((await credentials.load()).BOXAGENT_DECISION_MODEL, 'decision-model');
  const restarted = new StartupCoordinator(options);
  const resumed = await restarted.start();
  assert.equal(resumed.decisionPreviewMigrated, true);
  assert.equal(resumed.onboarding.step, 'providers');
  assert.equal(opened, 0);
  assert.equal(validated, 0);
  const blocked = await restarted.request('complete');
  assert.equal(blocked.error, 'capabilities_not_ready');
  assert.equal(blocked.capabilities.qwen.state, 'ready');
  assert.equal(blocked.capabilities.decision.state, 'invalid');
  assert.equal(opened, 0);
  decision = ready;
  const complete = await restarted.request('complete');
  assert.equal(complete.error, '');
  assert.equal(complete.canComplete, true);
  assert.equal(complete.decisionPreviewMigrated, false);
  assert.equal(opened, 1);
});

test('Engine failure leaves configuration operations available and blocks completion', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'key', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' });
  const ready = () => ({ state: 'ready', code: '' });
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({ microphone: 'denied', screen: 'denied', accessibility: false }) },
    runtime: { localStatus: async () => ({ core: ready(), memory: ready(), vision: ready() }), environment: value => value },
    ensureEngine: async () => { throw Error('broken Engine'); }, stopEngine: async () => {},
    enterDesktop: async () => assert.fail('Desktop must not open'), broadcast: () => {},
    validate: async () => ({ qwen: ready() }) });
  await coordinator.start();
  assert.equal(coordinator.snapshot().mode, 'needs_setup');
  assert.equal(coordinator.snapshot().capabilities.engine.state, 'unavailable');
  const result = await coordinator.request('complete');
  assert.equal(result.onboarding.completed, false);
  assert.equal(result.error, 'capabilities_not_ready');
  assert.equal((await coordinator.request('save', { DASHSCOPE_API_KEY: 'new-key' })).credentials.dashscope, true);
});
test('completion rechecks readiness and returning-user repair preserves completed', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'key', DEEPSEEK_API_KEY: 'task-key', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' });
  let healthy = true, opened = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, runtime: {
      localStatus: async () => Object.fromEntries(['core', 'memory', 'vision'].map(name => [name, { state: healthy ? 'ready' : 'missing', code: '' }])),
      environment: value => value }, ensureEngine: async () => {}, stopEngine: async () => {},
    enterDesktop: async () => { opened++; }, broadcast: () => {}, validate: async () => ({ qwen: { state: 'ready', code: '' }, decision: { state: 'ready', code: '' }, task: { state: 'ready', code: '' } }) });
  await coordinator.start();
  const complete = await coordinator.request('complete');
  assert.equal(complete.onboarding.completed, true);
  assert.equal(opened, 1);
  healthy = false;
  const repair = await coordinator.request('repair');
  assert.equal(repair.onboarding.completed, true);
  assert.equal((await coordinator.request('complete')).error, 'capabilities_not_ready');
  assert.equal((await readState(coordinator.stateFile)).completed, true);
});
test('flow state is validated and persisted without capabilities or credentials', async t => {
  const { data } = await fixture(t);
  const file = path.join(data, 'state.json');
  await atomicWrite(file, { version: 1, completed: false, step: 'providers', completedAt: null });
  assert.equal((await readState(file)).step, 'providers');
  assert.deepEqual(Object.keys(await readState(file)).sort(), ['version', 'completed', 'step', 'completedAt'].sort());
});
test('refreshing inline WeChat repair does not navigate the wizard or restart the Engine', async t => {
  const { data, credentials } = await fixture(t);
  let refreshes = 0;
  const coordinator = new StartupCoordinator({
    paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) },
    wechat: { snapshot: () => ({}), refresh: async () => { refreshes++; } },
    ensureEngine: async () => assert.fail('repair navigation must not start the Engine'),
    stopEngine: async () => assert.fail('repair navigation must not stop the Engine'),
    enterDesktop: async () => {}, broadcast: () => {},
  });
  coordinator.state = { version: 1, completed: true, step: 'ready', completedAt: '2026-12-06T00:00:00Z' };
  await atomicWrite(coordinator.stateFile, coordinator.state);
  const result = await coordinator.request('wechat-refresh');
  assert.equal(result.error, '');
  assert.equal(result.onboarding.step, 'ready');
  assert.equal(refreshes, 1);
  assert.equal((await readState(coordinator.stateFile)).step, 'ready');
});
test('normal desktop can authorize a separate WeChat account using the shared setup operations', async t => {
  const { data, credentials } = await fixture(t);
  const { DevWeChatRepair, withDevWeChat } = require('../startup/dev-wechat.cjs');
  const events = [];
  const root = path.join(data, 'db_storage');
  const material = '{"keys":{"fixture.db":"' + 'a'.repeat(64) + '"}}';
  const base = { BOXAGENT_WECHAT_ENABLED: '1', BOXAGENT_WECHAT_KEYS: '/legacy/report', BOXAGENT_WECHAT_DB_ROOT: '/legacy/account',
    BOXAGENT_WECHAT_KEY_MATERIAL: 'legacy', DEEPSEEK_API_KEY: 'unrelated' };
  let verified = false;
  let engineBusy = false;
  const wechat = {
    snapshot: () => ({ reading: { state: verified ? 'ready' : 'missing' }, listening: { state: verified ? 'ready' : 'missing' } }),
    useExisting: async app => { events.push('replica'); await credentials.save({ BOXAGENT_WECHAT_APP: app }); },
    currentAccount: async () => root,
    resetAccountChecks: () => { verified = false; },
    capture: async () => {
      events.push('capture');
      assert.equal((await credentials.load()).BOXAGENT_WECHAT_DB_ROOT, root);
      await credentials.save({ BOXAGENT_WECHAT_KEY_MATERIAL: material });
    },
    verify: async (_signal, native) => { events.push(native ? 'dry-run' : 'verify'); },
  };
  const controller = new DevWeChatRepair({ paths: { python: process.execPath }, credentials, wechat,
    broadcast: () => {}, pause: async () => { events.push('pause'); }, apply: async () => {
      events.push('apply');
      if (engineBusy) throw Error('wechat_repair_engine_busy');
    } });
  assert.equal(await controller.environment(base), base);
  assert.equal(withDevWeChat(base, { BOXAGENT_WECHAT_ENABLED: '0' }).BOXAGENT_WECHAT_ENABLED, '0');
  const app = path.join(data, 'WeChat-BoxAgent.app');
  await controller.request('wechat-use-existing', { app });
  const account = await controller.request('wechat-current-account');
  assert.equal(account.credentials.wechatAccountSelected, true);
  assert.equal(account.credentials.wechatConfigured, false);
  assert.deepEqual(await controller.environment(base), {
    ...base, BOXAGENT_WECHAT_ENABLED: '0', BOXAGENT_WECHAT_APP: app, BOXAGENT_WECHAT_DB_ROOT: root,
    BOXAGENT_WECHAT_KEY_MATERIAL: '', BOXAGENT_WECHAT_KEYS: '', BOXAGENT_WECHAT_LLDB: '', BOXAGENT_WECHAT_CONFIG_MANAGED: '1',
  });
  assert.equal((await controller.request('wechat-enable')).error, 'wechat_validation_failed');
  events.length = 0;
  assert.equal((await controller.request('wechat-capture')).credentials.wechatConfigured, true);
  await controller.request('wechat-native');
  verified = true;
  assert.equal((await controller.request('wechat-enable')).credentials.wechatEnabled, true);
  assert.equal((await controller.environment(base)).BOXAGENT_WECHAT_KEY_MATERIAL, material);
  assert.deepEqual(events, ['pause', 'capture', 'apply', 'pause', 'dry-run', 'apply', 'verify', 'apply']);
  engineBusy = true;
  const pending = await controller.request('wechat-disable');
  assert.equal(pending.credentials.wechatEnabled, false);
  assert.equal(pending.applyPending, true);
  assert.equal(pending.error, 'wechat_repair_engine_busy');
  engineBusy = false;
  assert.equal((await controller.request('wechat-apply')).applyPending, false);
});
test('cancelling a desktop sign-in restores the Engine and never enables WeChat', async t => {
  const { credentials } = await fixture(t);
  const { DevWeChatRepair } = require('../startup/dev-wechat.cjs');
  let started, restarts = 0;
  const capturing = new Promise(resolve => { started = resolve; });
  const controller = new DevWeChatRepair({ paths: { python: process.execPath }, credentials, broadcast: () => {},
    pause: async () => {}, apply: async () => { restarts++; }, wechat: {
      snapshot: () => ({}),
      capture: async signal => new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => reject(Error('private fixture message')), { once: true });
        started();
      }),
    },
  });
  const login = controller.request('wechat-capture');
  await capturing;
  await controller.request('cancel');
  const result = await login;
  assert.equal(result.error, 'cancelled');
  assert.equal(result.busy, false);
  assert.equal(result.credentials.wechatEnabled, false);
  assert.equal(restarts, 1);
});
test('WeChat preflight history survives restart and follows the current authorization', async t => {
  const { data, credentials } = await fixture(t);
  const { WeChatSetup } = require('../startup/wechat.cjs');
  const originalRoot = path.join(data, 'account-one', 'db_storage');
  const material = JSON.stringify({ keys: { 'message/message_0.db': 'a'.repeat(64) } });
  const paths = { data, root: data, runtime: data };
  const setup = new WeChatSetup(paths, credentials);
  await credentials.save({
    BOXAGENT_WECHAT_DB_ROOT: originalRoot, BOXAGENT_WECHAT_KEY_MATERIAL: material,
  });
  assert.deepEqual(await setup.latestPreflights(), {});
  const ready = { state: 'ready', code: '' };
  await Promise.all([
    setup.trackPreflight('reading', async () => ({ reading: ready, listening: ready })),
    setup.trackPreflight('sending', async () => ({ sending: ready, text: 'private content' })),
  ]);
  const reopened = new WeChatSetup(paths, credentials);
  const saved = await reopened.latestPreflights();
  assert.deepEqual(Object.keys(saved), ['reading', 'listening', 'sending']);
  assert.ok(Object.values(saved).every(value => value.state === 'ready' && value.checked_at > 0));
  const file = await fs.readFile(reopened.preflightFile, 'utf8');
  for (const privateValue of [originalRoot, material, 'a'.repeat(64), 'private content']) {
    assert.ok(!file.includes(privateValue));
  }
  await credentials.save({ BOXAGENT_WECHAT_ENABLED: '1' });
  assert.deepEqual(await reopened.latestPreflights(), saved);
  await assert.rejects(reopened.trackPreflight('sending', async () => {
    throw Error('failed');
  }), /failed/);
  const failed = await reopened.latestPreflights();
  assert.equal(failed.sending.state, 'unavailable');
  assert.deepEqual(failed.reading, saved.reading);
  await reopened.trackPreflight('reading', async () => {
    await credentials.save({ BOXAGENT_WECHAT_DB_ROOT: path.join(data, 'account-two', 'db_storage') });
    return { reading: ready, listening: ready };
  });
  assert.deepEqual(await reopened.latestPreflights(), {});
  await credentials.save({ BOXAGENT_WECHAT_DB_ROOT: originalRoot });
  assert.deepEqual(await reopened.latestPreflights(), failed);
  await credentials.save({ BOXAGENT_WECHAT_KEY_MATERIAL: material.replace('aaaa', 'bbbb') });
  assert.deepEqual(await reopened.latestPreflights(), {});
});

test('WeChat account and app paths come from the host picker', async t => {
  const { data } = await fixture(t);
  const { wechatAction } = require('../startup/wechat-actions.cjs');
  const root = path.join(data, 'db_storage');
  await fs.mkdir(root);
  const options = { app: { getPath: () => data },
    dialog: { showOpenDialog: async () => ({ canceled: false, filePaths: [root] }) } };
  for (const method of ['wechat-account', 'wechat-use-existing', 'wechat-prepare'])
    await assert.rejects(wechatAction({ ...options, method }), /invalid_setup_method/);
  assert.deepEqual(await wechatAction({ ...options, method: 'wechat-choose-account' }),
    { method: 'wechat-account', params: { root: await fs.realpath(root) } });
  assert.deepEqual(await wechatAction({ ...options, method: 'wechat-current-account' }),
    { method: 'wechat-current-account', params: {} });
});
test('QR sign-in selects the new account even when a previous account was enabled', async t => {
  const { data, credentials } = await fixture(t);
  const { WeChatSetup } = require('../startup/wechat.cjs');
  const previous = path.join(data, 'previous/db_storage');
  const current = path.join(data, 'current/db_storage');
  const saved = { BOXAGENT_WECHAT_DB_ROOT: previous, BOXAGENT_WECHAT_ENABLED: '1' };
  await credentials.save(saved);
  const roots = [];
  const setup = new WeChatSetup({ data, root: data, runtime: data }, credentials, {
    execute: async (_path, _args, options) => {
      const request = JSON.parse(options.input);
      roots.push(request.root);
      return JSON.stringify({ ok: true, result: { root: request.root || current, material: { 'session/session.db': 'a'.repeat(64) } } });
    },
  });
  const { signal } = new AbortController();
  await setup.capture(signal);
  assert.equal((await credentials.load()).BOXAGENT_WECHAT_DB_ROOT, current);
  assert.equal((await credentials.summary()).wechatEnabled, false);
  await credentials.save(saved);
  await setup.capture(signal, true);
  assert.equal((await credentials.load()).BOXAGENT_WECHAT_DB_ROOT, previous);
  assert.equal((await credentials.summary()).wechatEnabled, true);
  assert.deepEqual(roots, ['', previous]);
});
test('cancelled subprocess is reaped even when it handles termination with a zero exit', async () => {
  const { run } = require('../startup/process.cjs');
  const controller = new AbortController();
  const operation = run(process.execPath, ['-e', "process.on('SIGTERM', () => process.exit(0)); console.error('ready'); setInterval(() => {}, 1000)"],
    { signal: controller.signal, progress: () => controller.abort() });
  await assert.rejects(operation, /cancelled/);
});

test('returning users start after core/Engine checks without reloading large models', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'key', DEEPSEEK_API_KEY: 'task-key', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' });
  const checked = [];
  let opened = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, runtime: {
      localStatus: async (_config, _signal, components) => {
        checked.push(...components);
        return { embedding: { state: 'ready', code: '' }, core: { state: 'ready', code: '' } };
      }, environment: value => value }, ensureEngine: async () => {}, stopEngine: async () => {},
    enterDesktop: async () => { opened++; }, broadcast: () => {} });
  await atomicWrite(coordinator.stateFile, { version: 1, completed: true, step: 'ready', completedAt: new Date().toISOString() });
  const snapshot = await coordinator.start();
  assert.deepEqual(checked, ['core', 'embedding']);
  assert.equal(opened, 1);
  assert.equal(snapshot.capabilities.engine.state, 'ready');
  assert.equal(snapshot.canComplete, false, 'Must not fabricate model readiness');
});

test('missing or invalid DeepSeek credentials block completion even when Qwen and local components are ready', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'qwen', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' });
  const ready = () => ({ state: 'ready', code: '' });
  let opened = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, runtime: { localStatus: async () => ({ core: ready(), memory: ready(), vision: ready() }), environment: value => value },
    ensureEngine: async () => {}, stopEngine: async () => {}, enterDesktop: async () => { opened++; }, broadcast: () => {},
    validate: async config => ({ qwen: ready(), decision: ready(), task: !config.DEEPSEEK_API_KEY ? { state: 'missing', code: 'task_configuration_missing' } :
      config.DEEPSEEK_API_KEY === 'valid-task-key' ? ready() : { state: 'invalid', code: 'deepseek_auth_failed' } }) });
  await coordinator.start();
  assert.equal((await coordinator.request('complete')).onboarding.completed, false);
  await coordinator.request('save', { DEEPSEEK_API_KEY: 'invalid-task-key' });
  const invalid = await coordinator.request('complete');
  assert.equal(invalid.error, 'capabilities_not_ready');
  assert.equal(invalid.capabilities.task.code, 'deepseek_auth_failed');
  assert.equal(opened, 0);
  await coordinator.request('save', { DEEPSEEK_API_KEY: 'valid-task-key' });
  assert.equal((await coordinator.request('complete')).onboarding.completed, true);
  assert.equal(opened, 1);
});

test('previously completed users without DeepSeek return to key setup and keep their saved state', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'qwen', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'test' });
  let opened = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, runtime: { localStatus: async () => ({ core: { state: 'ready', code: '' } }), environment: value => value },
    ensureEngine: async () => {}, stopEngine: async () => {}, enterDesktop: async () => { opened++; }, broadcast: () => {} });
  await atomicWrite(coordinator.stateFile, { version: 1, completed: true, step: 'ready', completedAt: new Date().toISOString() });
  const snapshot = await coordinator.start();
  assert.equal(snapshot.onboarding.step, 'providers');
  assert.equal(snapshot.mode, 'repair');
  assert.equal(snapshot.canComplete, false);
  assert.equal(opened, 0);
  assert.equal((await readState(coordinator.stateFile)).completed, true);
  assert.equal((await credentials.load()).DASHSCOPE_API_KEY, 'qwen');
});

test('subprocess output limit waits for forced termination before rejecting', async () => {
  const { run } = require('../startup/process.cjs');
  const started = Date.now();
  await assert.rejects(run(process.execPath, ['-e', "process.on('SIGTERM', () => {}); process.stdout.write('x'.repeat(1100000)); setInterval(() => {}, 1000)"]), /process_output_limit/);
  assert.ok(Date.now() - started >= 1900, 'Resolved before reaping the child that ignored SIGTERM');
});

test('auto-detected tools are passed into the Engine, with no tool paths or keys in UI snapshots', async t => {
  const { data, credentials } = await fixture(t);
  let environment;
  const tools = { codex: '/private/runtime/codex', client: '/private/runtime/SkyComputerUseClient' };
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) },
    runtime: { localStatus: async () => ({ core: { state: 'ready', code: '' } }), environment: config => config },
    detectTools: async () => tools,
    ensureEngine: async value => { environment = value; }, stopEngine: async () => {}, enterDesktop: async () => {}, broadcast: () => {} });
  const result = await coordinator.start();
  assert.equal(environment.BOXAGENT_CODEX_BIN, tools.codex);
  assert.equal(environment.BOXAGENT_COMPUTER_USE_CLIENT, tools.client);
  assert.equal(result.capabilities.app_server.state, 'ready');
  assert.equal(result.capabilities.computer_use.state, 'ready');
  assert.equal(result.capabilities.desktop.state, 'ready');
  assert.ok(!JSON.stringify(result).includes('/private/runtime'));
  assert.equal((await credentials.load()).BOXAGENT_CODEX_BIN, undefined, 'Automatic discovery must not persist stale installation paths');
});

test('unfinished onboarding resumes its saved step and verifies saved keys only on completion', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'saved-qwen', DEEPSEEK_API_KEY: 'saved-task', BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'saved-space' });
  let validations = 0, opened = 0;
  const ready = () => ({ state: 'ready', code: '' });
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, runtime: {
      localStatus: async () => ({ core: ready(), memory: ready(), vision: ready() }), environment: config => config,
      install: async () => assert.fail('Downloaded or installed on resumed setup'),
    }, ensureEngine: async () => {}, stopEngine: async () => {}, enterDesktop: async () => { opened++; }, broadcast: () => {},
    validate: async config => { validations++; assert.equal(config.DEEPSEEK_API_KEY, 'saved-task'); return { qwen: ready(), decision: ready(), task: ready() }; } });
  await atomicWrite(coordinator.stateFile, { version: 1, completed: false, step: 'permissions', completedAt: null });
  const resumed = await coordinator.start();
  assert.equal(resumed.onboarding.step, 'permissions');
  assert.equal(resumed.credentials.deepseek, true);
  assert.equal(validations, 0);
  await coordinator.request('step', { step: 'ready' });
  assert.equal((await coordinator.request('complete')).onboarding.completed, true);
  assert.equal(validations, 1);
  assert.equal(opened, 1);
});

test('embedding download has a 15-minute deadline and preserves the chosen storage mode', async t => {
  const { data, credentials } = await fixture(t);
  const paths = { data, root: data, runtime: data, resources: data, model: data, pythonSource: data };
  const calls = [];
  const runtime = new PackagedRuntime(paths, { execute: async (_python, args, options) => {
    const component = args[2];
    calls.push({ component, timeout: options.timeout, keep: options.env.BOXAGENT_EMBEDDING_KEEP_MULTIMODAL });
    return JSON.stringify(component === 'embedding'
      ? { state: 'missing', code: 'embedding_missing' } : { state: 'ready', code: '' });
  } });
  assert.equal((await credentials.summary()).embeddingKeepMultimodal, false);
  for (const invalid of ['', 'true', 'yes', '2']) {
    await assert.rejects(credentials.save({ BOXAGENT_EMBEDDING_KEEP_MULTIMODAL: invalid }), /invalid_configuration/);
  }
  await credentials.save({ BOXAGENT_EMBEDDING_KEEP_MULTIMODAL: '1' });
  const config = await new CredentialStore(credentials.file, encryption).load();
  assert.equal((await credentials.summary()).embeddingKeepMultimodal, true);
  for (const component of ['prepare-memory', 'core', 'memory', 'vision']) await runtime.probe('/unused', component, config);
  await assert.rejects(runtime.probe('/unused', 'embedding', config), /embedding_missing/);
  assert.deepEqual(calls.map(call => call.timeout), [900000, 180000, 180000, 180000, 180000]);
  assert.ok(calls.every(call => call.keep === '1'));
  await credentials.save({ BOXAGENT_EMBEDDING_KEEP_MULTIMODAL: '0' });
  assert.equal((await credentials.summary()).embeddingKeepMultimodal, false);
  assert.equal(runtime.environment(await credentials.load()).BOXAGENT_EMBEDDING_KEEP_MULTIMODAL, '0');
});

test('previously completed users repair a missing embedding before the Engine starts', async t => {
  const { data, credentials } = await fixture(t);
  await credentials.save({ DASHSCOPE_API_KEY: 'qwen', DEEPSEEK_API_KEY: 'deepseek',
    BOXAGENT_DASHSCOPE_WORKSPACE_ID: 'workspace' });
  const ready = { state: 'ready', code: '' };
  const missing = { state: 'missing', code: 'embedding_missing' };
  let starts = 0;
  const coordinator = new StartupCoordinator({ paths: { data, root: data, packaged: true }, credentials,
    permissions: { snapshot: () => ({}) }, detectTools: async () => ({}),
    wechat: { snapshot: () => ({}), manifest: async () => {} },
    runtime: { localStatus: async () => ({ core: ready, embedding: missing, memory: missing }),
      environment: value => value },
    ensureEngine: async () => { starts++; }, stopEngine: async () => {}, enterDesktop: async () => { assert.fail('desktop opened'); },
    broadcast: () => {},
  });
  await atomicWrite(coordinator.stateFile, { version: 1, completed: true, step: 'ready', completedAt: '2026-12-01T00:00:00Z' });
  const startup = await coordinator.start();
  assert.equal(starts, 0);
  assert.equal(startup.mode, 'repair');
  assert.equal(startup.onboarding.step, 'components');
  assert.equal(startup.capabilities.memory.code, 'embedding_missing');

  coordinator.capabilities.decision = ready;
  const after = await coordinator.request('save', { BOXAGENT_EMBEDDING_KEEP_MULTIMODAL: '1' });
  assert.equal(after.credentials.embeddingKeepMultimodal, true);
  assert.equal(after.capabilities.decision.state, 'ready');
});
