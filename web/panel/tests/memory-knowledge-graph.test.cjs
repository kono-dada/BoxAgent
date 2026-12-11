const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const strings = require('../src/locales/en.json');
function loadModule(path, dependencies = {}) {
  const source = fs.readFileSync(require.resolve(path), 'utf8');
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: name => dependencies[name] ?? {} });
  return exports;
}

const api = loadModule('../src/memory-knowledge-graph.ts');

const user = 'kg:entity:user';
const jazz = 'kg:entity:爵士乐';
const makeClaim = (claim_id, predicate, value, status = 'active', subject = 'user') => ({
  claim_id, predicate, value, status, subject, source_ids: ['D1:1'], resolved_source_ids: ['n1'],
});
const card = {
  card_id: 'music', person: 'Leon', topic: '音乐', date: '2026-12-06',
  entities: ['Jazz Club', '爵士乐', 'system'], source_ids: ['D2:1'], resolved_source_ids: ['n2'],
};
const graph = {
  nodes: [
    { id: 'n1', type: 'EVENT', content: '我喜欢爵士乐', metadata: { entities: [' 爵士乐 ', 'user', 'assistant'] } },
    { id: 'n2', type: 'EVENT', content: '去 Jazz Club', metadata: { entities: ['JAZZ CLUB', '阿青'] } },
  ],
  edges: [{ id: 'old', source: 'n1', target: 'n2', type: 'TEMPORAL', subtype: 'PRECEDES' }],
  profile: { version: 1, fields: [
    { path: 'identity.name', value: 'Leon', source_memory_ids: ['n1'] },
    { path: 'preferences.music', value: ['爵士乐', '古典乐', '爵士乐'], source_memory_ids: ['n1'] },
  ] },
  claims: [
    makeClaim('a', 'hobby', '爵士乐', 'active', 'LEON'),
    makeClaim('b', 'nickname', '李勇', 'superseded'),
    makeClaim('c', 'nickname', 'Leon'),
    makeClaim('d', 'nickname', '小艾', 'active', 'Alex'),
  ],
  cards: [card, card],
};

test('projects profile, claims and cards into stable entities with grounded relationships', () => {
  const before = JSON.stringify(graph);
  const result = api.buildKnowledgeGraph(graph, { showEvidence: false });
  assert.equal(JSON.stringify(graph), before);
  assert.ok(result.hasKnowledge);
  assert.equal(result.entities.get(user).label, '用户 (Leon)');
  assert.ok(result.entities.get(user).aliases.includes('用户'));
  assert.equal(result.entities.get(user).claims.find(row => row.claim_id === 'b').status, 'superseded');
  assert.equal(result.entities.get(user).profileFields[0].path, 'identity.name');
  assert.equal(result.entities.get(jazz).cards.length, 1);
  assert.deepEqual(Array.from(result.entities.get(jazz).sourceIds), ['n1', 'n2']);
  assert.equal(result.entities.get('kg:entity:jazz club').cards[0].card_id, 'music');
  assert.deepEqual(Array.from(result.entities.get('kg:entity:jazz club').sourceIds), ['n2']);
  assert.equal(result.entities.has('kg:entity:阿青'), false);
  assert.equal(result.nodes.some(node => node.id === 'kg:entity:阿青'), false);
  assert.equal(result.entities.has('kg:entity:system'), false);
  assert.equal(result.cards.get('kg:card:music'), card);
  for (const [from, to, label] of [
    [user, jazz, '音乐偏好'], [user, jazz, '爱好'], ['kg:entity:alex', 'kg:entity:小艾', '称呼'],
    [user, 'kg:card:music', '主题'], ['kg:card:music', jazz, '涉及'],
  ]) {
    assert.equal(result.edges.filter(edge =>
      edge.source === from && edge.target === to && edge.subtype === label).length, 1);
  }
  assert.equal(result.edges.some(edge => edge.target === 'kg:entity:李勇'), false);
  assert.equal(result.edges.some(edge => edge.source === edge.target), false);
  assert.equal(result.nodes.some(node => node.type === 'EVENT'), false);
});

test('includes evidence when requested and preserves raw fallback without knowledge', () => {
  const expanded = api.buildKnowledgeGraph(graph, { showEvidence: true });
  for (const [from, to] of [['n1', jazz], ['n2', jazz], ['n2', 'kg:card:music']]) {
    assert.ok(expanded.edges.some(edge =>
      edge.source === from && edge.target === to && edge.subtype === '证据'));
  }
  assert.deepEqual(Array.from(expanded.nodes.filter(node => node.type === 'EVENT'), row => row.id), ['n1', 'n2']);
  const raw = {
    nodes: [{ id: 'n1', type: 'EVENT', content: '原话', metadata: { entities: ['assistant', '仅出现在原话中的人'] } },
      { id: 'n2', type: 'EVENT', content: '原话二' }],
    edges: graph.edges,
  };
  const fallback = api.buildKnowledgeGraph(raw, { showEvidence: false });
  assert.equal(fallback.hasKnowledge, false);
  assert.equal(fallback.nodes.length, 2);
  assert.ok(!fallback.entities.has('kg:entity:仅出现在原话中的人'));
  assert.equal(fallback.edges[0].id, 'old');
  for (const label of api.knowledgeRelationLabels) assert.ok(strings[label], label);
});

test('projects completed task episodes and their originating events as causal evidence', () => {
  const task = {
    id: 'task:report', content: '生成校验报告', type: 'EPISODE', metadata: { source: 'task_result' },
  };
  const source = { id: 'request', content: '请生成校验报告', type: 'EVENT' };
  const graph = {
    nodes: [task, source, { id: 'unrelated', content: '另一个请求', type: 'EVENT' }],
    edges: [{ id: 'link', source: task.id, target: source.id, type: 'CAUSAL', subtype: 'RESULT_OF' }],
  };
  const result = api.buildKnowledgeGraph(graph, { showEvidence: false });
  assert.equal(result.hasKnowledge, true);
  assert.equal(result.nodes.find(row => row.id === task.id).label, '完成任务 · 生成校验报告');
  assert.deepEqual(Array.from(result.taskSources.get(task.id)), [source.id]);
  assert.ok(result.nodes.some(row => row.id === source.id));
  assert.ok(!result.nodes.some(row => row.id === 'unrelated'));
  assert.deepEqual(Array.from(result.edges, edge => [edge.source, edge.target, edge.type, edge.subtype]),
    [[task.id, source.id, 'CAUSAL', 'RESULT_OF']]);
  assert.equal(strings[api.taskResultLabel], 'Completed task');
  assert.equal(strings['源于请求'], 'Result of request');
});

test('retains historical details on existing entities without creating orphan vertices', () => {
  const history = {
    nodes: graph.nodes,
    edges: [],
    claims: [
      makeClaim('old-name', 'nickname', '李勇', 'superseded'),
      makeClaim('old-role', 'occupation', '律师', 'retracted'),
      makeClaim('historic-jazz', 'hobby', '爵士乐', 'superseded', 'Archived artist'),
      makeClaim('self-loop', 'nickname', 'Unrelated', 'active', 'Unrelated'),
      makeClaim('retired', 'device', 'Tablet', 'retracted', 'Unknown colleague'),
    ],
    cards: [card],
  };
  const result = api.buildKnowledgeGraph(history, { showEvidence: true });
  const absent = ['李勇', '律师', 'archived artist', 'unrelated', 'unknown colleague', 'tablet'];
  for (const label of absent) {
    assert.ok(!result.entities.has(`kg:entity:${label}`));
    assert.ok(!result.nodes.some(node => node.id === `kg:entity:${label}`));
  }
  assert.deepEqual(Array.from(result.entities.get(user).claims, claim => claim.claim_id),
    ['old-name', 'old-role']);
  assert.equal(result.entities.get(jazz).claims[0].claim_id, 'historic-jazz');
  assert.ok(!result.edges.some(edge => edge.subtype === '爱好'));
});

test('authoritative deletion refresh removes stale nodes, derived records and causal edges', () => {
  const { reconcileGraph } = loadModule('../src/MemoryExplorer.tsx', {
    './memory-curations': loadModule('../src/memory-curations.ts'),
    './memory-structured': loadModule('../src/memory-structured.ts'),
  });
  const task = { id: 'task:report', type: 'EPISODE', content: 'Report', source: 'task_result' };
  const base = {
    ...graph,
    nodes: [...graph.nodes, task, { id: 'old-entity', type: 'ENTITY' }],
    edges: [...graph.edges, { id: 'causal', source: task.id, target: 'n1', type: 'CAUSAL', subtype: 'RESULT_OF' }],
    admissions: [{ job_id: 'latest', occurred_at: 100, role: 'assistant' }],
  };
  const snapshot = {
    nodes: [graph.nodes[1], task], edges: [], claims: [], cards: [],
    profile: { version: 2, fields: [] }, statistics: { node_count: 2, edge_count: 0 },
    admissions: [{ job_id: 'older', occurred_at: 98, role: 'user' }],
  };
  const refreshed = reconcileGraph(base, snapshot);
  assert.deepEqual(refreshed.nodes, snapshot.nodes);
  assert.deepEqual(refreshed.edges, []);
  assert.equal(refreshed.statistics.node_count, 2);
  assert.deepEqual(Array.from(refreshed.admissions, row => row.job_id), ['latest', 'older']);
  const projected = api.buildKnowledgeGraph(refreshed, { showEvidence: true });
  assert.equal(projected.entities.size, 1);
  assert.equal(projected.cards.size, 0);
  assert.equal(projected.edges.length, 0);
  assert.ok(!projected.nodes.some(node => node.id === 'n1' || node.id === 'old-entity'));
  assert.ok(projected.nodes.some(node => node.id === task.id));
});
