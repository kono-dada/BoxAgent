const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const strings = require('../src/locales/en.json');

function loadModule(relativePath) {
  const source = fs.readFileSync(require.resolve(relativePath), 'utf8');
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: () => ({ t: (text) => strings[text] ?? text }) });
  return exports;
}

const { mergeGraph } = loadModule('../src/MemoryExplorer.tsx');
const { claimStatusLabels, filterStructuredMemory, withoutDeletedMemory } = loadModule('../src/memory-structured.ts');
const graph = {
  nodes: [{ id: 'old', content: '我叫李勇' }, { id: 'new', content: '现在叫我 Leon' }],
  edges: [{ id: 'e', source: 'old', target: 'new' }],
  profile: { version: 2, fields: [
    { path: 'identity.name', value: 'Leon', source_memory_ids: ['new'] },
  ] },
  claims: [
    { claim_id: 'c2', subject: '用户', predicate: 'nickname', value: 'Leon', status: 'active', resolved_source_ids: ['new'] },
    { claim_id: 'c1', subject: '用户', predicate: 'nickname', value: '李勇', status: 'superseded', resolved_source_ids: ['old'] },
    { claim_id: 'c0', subject: '用户', predicate: 'residence', value: '苏州', status: 'retracted', resolved_source_ids: ['new'] },
  ],
  cards: [{ card_id: 'card', topic: 'How to address the user', person: '用户',
    summary: 'A name correction', entities: ['Leon'], resolved_source_ids: ['new'] }],
};

test('neighbor merge keeps omitted structured data and accepts explicit empty projections', () => {
  const patch = { nodes: [{ id: 'older' }], edges: [] };
  const merged = mergeGraph(graph, patch);
  assert.equal(merged.nodes.length, 3);
  assert.equal(merged.profile, graph.profile);
  assert.equal(merged.claims, graph.claims);
  assert.equal(merged.cards, graph.cards);

  const empty = { profile: { version: 3, fields: [] }, claims: [], cards: [] };
  const replaced = mergeGraph(graph, { ...patch, ...empty });
  assert.equal(replaced.profile, empty.profile);
  assert.equal(replaced.claims, empty.claims);
  assert.equal(replaced.cards, empty.cards);
});

test('all statuses expose history and status pills filter active or superseded', () => {
  const ids = (status) => Array.from(filterStructuredMemory(graph, '', status).claims, (row) => row.claim_id);
  assert.deepEqual(ids('all'), ['c2', 'c1', 'c0']);
  assert.deepEqual(ids('active'), ['c2']);
  assert.deepEqual(ids('superseded'), ['c1']);
});

test('search matches profile paths and values, claim fields and status, and card data', () => {
  const result = filterStructuredMemory(graph, ' LEON ', 'all');
  assert.equal(result.fields[0].path, 'identity.name');
  assert.equal(result.claims[0].claim_id, 'c2');
  assert.equal(result.cards[0].card_id, 'card');
  assert.equal(filterStructuredMemory(graph, 'identity.', 'all').fields.length, 1);
  assert.equal(filterStructuredMemory(graph, 'nickname', 'all').claims.length, 2);
  assert.equal(filterStructuredMemory(graph, '用户', 'all').claims.length, 3);
  assert.equal(filterStructuredMemory(graph, 'superseded', 'all').claims[0].value, '李勇');
  assert.equal(filterStructuredMemory(graph, 'How to address', 'all').cards.length, 1);
  assert.equal(filterStructuredMemory(graph, '用户', 'all').cards.length, 1);
  assert.equal(filterStructuredMemory(graph, 'correction', 'all').cards.length, 1);
  assert.equal(filterStructuredMemory(graph, 'Leon', 'superseded').claims.length, 0);
});

test('failed refresh cannot leave deleted sources or their derived records in the visible snapshot', () => {
  const filtered = withoutDeletedMemory(graph, new Set(['new']));
  assert.deepEqual(Array.from(filtered.nodes, (row) => row.id), ['old']);
  assert.equal(filtered.edges.length, 0);
  assert.equal(filtered.profile.fields.length, 0);
  assert.deepEqual(Array.from(filtered.claims, (row) => row.claim_id), ['c1']);
  assert.equal(filtered.cards.length, 0);
});

test('structured controls and inspector labels have English translations', () => {
  const source = fs.readFileSync(require.resolve('../src/MemoryStructured.tsx'), 'utf8');
  const keys = [
    ...Array.from(source.matchAll(/t\('([^']+)'/g), ([, key]) => key),
    ...Object.values(claimStatusLabels), '全部', '画像与事实', '该来源节点已无法载入。',
  ];
  for (const key of keys) assert.ok(strings[key], `Missing English localization for ${key}`);
  assert.equal(strings['画像与事实'], 'Profile & Facts');
});
