const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const strings = require('../src/locales/en.json');

function loadModule(path) {
  const source = fs.readFileSync(require.resolve(path), 'utf8');
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: () => ({}) });
  return exports;
}

const { curationStatusLabels, filterCurations, mergeCurations, parseCurationPayload, upsertCuration } =
  loadModule('../src/memory-curations.ts');
const {
  admissionReasonLabels, admissionRole, admissionRoleLabels, admissionSignalLabels, admissionStatusLabels, filterAdmissions,
  mergeAdmissions, parseAdmissionPayload, upsertAdmission,
} = loadModule('../src/memory-curations.ts');
const { mergeGraph } = loadModule('../src/MemoryExplorer.tsx');
const queued = {
  job_id: 'j1', status: 'queued', instruction: '记住正确的歌名', session_id: 's1',
  created_at: 123, updated_at: 123, completed_at: null, reason: '',
  remembered_id: '', remembered_text: '', forgotten: [], profile_changed: [], profile_removed: [], error: '',
};
const running = { ...queued, status: 'running', updated_at: 124 };
const completed = {
  ...queued, status: 'completed', updated_at: 125, completed_at: 125,
  reason: '用户说明了正确的名称', remembered_id: 'm2', remembered_text: '我喜欢《锡林河》。',
  forgotten: [{ id: 'm1', content: '之前写成西林和' }],
  profile_changed: [{ path: 'preferences.music', value: ['锡林河', 'Indie Folk'] }],
  profile_removed: ['preferences.artist'],
};
const failed = { ...queued, job_id: 'j2', status: 'failed', error: 'TimeoutError', completed_at: 124 };

test('event payloads require valid identity, timestamps and change records', () => {
  assert.equal(parseCurationPayload(completed), completed);
  assert.equal(parseCurationPayload(queued), queued);
  for (const raw of [null, [], {}, { ...queued, job_id: '  ' }, { ...queued, status: 'constructor' },
    { ...queued, completed_at: undefined }, { ...queued, created_at: Infinity },
    { ...queued, instruction: [] }, { ...queued, forgotten: [{ id: 'm1' }] },
    { ...queued, profile_changed: [{ path: 'preferences.music' }] }, { ...queued, profile_removed: [0] }]) {
    assert.equal(parseCurationPayload(raw), null);
  }
});

test('curation updates replace by job ID, preserve newer state and keep at most 100 entries', () => {
  const list = upsertCuration(upsertCuration([queued], running), completed);
  assert.equal(list.length, 1);
  assert.equal(list[0], completed);
  assert.equal(upsertCuration(list, running)[0], completed);
  assert.equal(mergeCurations(list, [{ ...running, updated_at: completed.updated_at }])[0], completed);
  assert.deepEqual(Array.from(upsertCuration(list, failed), ({ job_id }) => job_id), ['j2', 'j1']);
  const rows = Array.from({ length: 100 }, (_, i) => ({ ...queued, job_id: `job-${i}`, created_at: i }));
  const bounded = upsertCuration(rows, completed);
  assert.equal(bounded.length, 100);
  assert.equal(bounded[0], completed);
  assert.equal(bounded.at(-1).job_id, 'job-1');
});

test('filter by lifecycle and search historical instructions and mutations', () => {
  const graph = { curations: [queued, { ...running, job_id: 'j3' }, { ...completed, job_id: 'j4' }, failed] };
  const ids = (filter, query = '') => Array.from(filterCurations(graph, query, filter), (row) => row.job_id);
  assert.deepEqual(ids('all'), ['j1', 'j3', 'j4', 'j2']);
  assert.deepEqual(ids('active'), ['j1', 'j3']);
  assert.deepEqual(ids('completed'), ['j4']);
  assert.deepEqual(ids('failed'), ['j2']);
  for (const query of ['西林和', '我喜欢', 'preferences.music', ' INDIE FOLK ', 'preferences.artist', 'm1']) {
    assert.deepEqual(ids('all', query), ['j4']);
  }
  assert.deepEqual(ids('failed', 'timeout'), ['j2']);
  assert.deepEqual(ids('completed', 'timeout'), []);
  assert.deepEqual(ids('active', '记住正确'), ['j1', 'j3']);
});

test('graph merge preserves omitted curation history and accepts replacement', () => {
  const graph = { nodes: [], edges: [], curations: [queued] };
  const patch = { nodes: [], edges: [] };
  assert.equal(mergeGraph(graph, patch).curations, graph.curations);
  const replacement = [completed];
  assert.equal(mergeGraph(graph, { ...patch, curations: replacement }).curations, replacement);
  const empty = [];
  assert.equal(mergeGraph(graph, { ...patch, curations: empty }).curations, empty);
});

test('curation labels have English translations', () => {
  const source = fs.readFileSync(require.resolve('../src/MemoryCurations.tsx'), 'utf8');
  const keys = [
    ...Array.from(source.matchAll(/t\('([^']+)'/g), ([, key]) => key),
    ...Object.values(curationStatusLabels), '全部', '进行中', '整理记录', '有新整理记录',
  ];
  for (const key of keys) assert.ok(strings[key], `Missing English translation for ${key}`);
});

const admitted = {
  job_id: 'a1', status: 'admitted', role: 'user', occurred_at: 123, session_id: 's1',
  source_event_id: 'event-1', memory_id: 'm1', content: '我喜欢爵士乐',
  score: .9, reason: 'admitted', signals: { recallable_evidence: .92 },
};
const rejected = {
  ...admitted, job_id: 'a2', status: 'rejected', memory_id: '', content: '现在几点',
  score: null, reason: 'current_only', signals: { current_only: .92 },
};

test('admission events validate score, status and numerical signals', () => {
  assert.equal(parseAdmissionPayload(admitted), admitted);
  assert.equal(parseAdmissionPayload(rejected), rejected);
  for (const row of [
    null, { ...admitted, status: 'pending' }, { ...admitted, occurred_at: Infinity },
    { ...admitted, score: '0.9' }, { ...admitted, signals: { current_only: NaN } },
    { ...admitted, content: null }, { ...admitted, signals: [] },
  ]) assert.equal(parseAdmissionPayload(row), null);
});

test('admission records normalize legacy role and localize all three sources', () => {
  const { role, ...legacy } = admitted;
  assert.equal(parseAdmissionPayload(legacy).role, 'user');
  assert.equal(parseAdmissionPayload({ ...legacy, role: 'agent' }).role, 'user');
  assert.equal(admissionRole(undefined), 'user');
  const assistant = parseAdmissionPayload({ ...rejected, role: 'assistant', reason: 'assistant_uncertain' });
  const task = parseAdmissionPayload({ ...admitted, role: 'task', reason: 'task_result' });
  assert.equal(admissionRoleLabels[assistant.role], '助手');
  assert.equal(admissionRoleLabels[task.role], '任务结果');
  assert.equal(admissionReasonLabels[assistant.reason], '不确定、拒绝或临时错误');
  assert.equal(admissionReasonLabels[task.reason], '已完成的执行结果');
  assert.equal(filterAdmissions({ admissions: [assistant, task] }, '助手', 'all', true)[0], assistant);
});

test('admission history retains the newest 100 and protects live changes from stale snapshots', () => {
  const changed = { ...admitted, occurred_at: 125 };
  const records = upsertAdmission([admitted, rejected], changed);
  assert.deepEqual(Array.from(records, row => row.job_id), ['a1', 'a2']);
  assert.equal(records[0], changed);
  assert.equal(mergeAdmissions(records, [admitted])[0], changed);
  assert.equal(mergeAdmissions(records, undefined), records);
  assert.equal(upsertAdmission([admitted], rejected)[0], rejected);
  const many = Array.from({ length: 105 }, (_, n) => ({ ...admitted, occurred_at: n, job_id: `job-${n}` }));
  const bounded = upsertAdmission(many, changed);
  assert.equal(bounded.length, 100);
  assert.equal(bounded.at(-1).job_id, 'job-6');
  const graph = { nodes: [], edges: [], admissions: records };
  assert.equal(mergeGraph(graph, { nodes: [], edges: [] }).admissions, records);
  assert.equal(mergeGraph(graph, { nodes: [], edges: [], admissions: many }).admissions, many);
});

test('automatic admission filters by status, rejected visibility and search', () => {
  const graph = { admissions: [admitted, rejected] };
  const ids = (query, status, showRejected) =>
    Array.from(filterAdmissions(graph, query, status, showRejected), row => row.job_id);
  assert.deepEqual(ids('', 'all', true), ['a1', 'a2']);
  assert.deepEqual(ids('', 'all', false), ['a1']);
  assert.deepEqual(ids('', 'rejected', false), []);
  assert.deepEqual(ids('闲聊', 'rejected', true), ['a2']);
  assert.deepEqual(ids('爵士乐', 'admitted', true), ['a1']);
});

test('admission and knowledge explorer controls are localized', () => {
  const files = ['../src/MemoryCurations.tsx', '../src/MemoryKnowledgeGraph.tsx'];
  const keys = files.flatMap(path => {
    const source = fs.readFileSync(require.resolve(path), 'utf8');
    return Array.from(source.matchAll(/\bt\('([^']+)'/g), ([, key]) => key);
  });
  keys.push(...Object.values(admissionStatusLabels), ...Object.values(admissionReasonLabels),
    ...Object.values(admissionSignalLabels), ...Object.values(admissionRoleLabels), '实体', '主题卡', '用户', '图谱视图', '知识图谱',
    '原始证据', '显示原文', '整理记录', '主动整理', '自动准入', '当前载入 {0} 个节点 / {1} 条关系');
  for (const key of keys) assert.ok(strings[key], `Missing English translation for ${key}`);
});
