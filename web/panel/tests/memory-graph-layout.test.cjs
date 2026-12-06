const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const panelRoot = path.resolve(__dirname, '..');

function loadTsModule(relPath) {
  const source = fs.readFileSync(path.join(panelRoot, relPath), 'utf8');
  const transpiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(transpiled, {
    module: mod,
    exports: mod.exports,
    require,
    console,
    Math,
    Map,
    Set,
    Array,
    Float64Array,
    Float32Array,
  });
  return mod.exports;
}

const { computeMemoryGraphLayout } = loadTsModule('src/memory-activation/graphLayout.ts');

const sampleNodes = [
  { id: 's1', type: 'SESSION', content: 'Session 1', timestamp: null, source: 'test', metadata: {} },
  { id: 'n1', type: 'NARRATIVE', content: 'Narrative 1', timestamp: null, source: 'test', metadata: {} },
  { id: 'e1', type: 'EVENT', content: 'Event 1', timestamp: null, source: 'test', metadata: {} },
  { id: 'e2', type: 'EVENT', content: 'Event 2', timestamp: null, source: 'test', metadata: {} },
  { id: 'ent1', type: 'ENTITY', content: 'Entity 1', timestamp: null, source: 'test', metadata: {} },
];

const sampleEdges = [
  { id: 'ed1', source: 'e1', target: 'e2', type: 'TEMPORAL', subtype: 'PRECEDES' },
  { id: 'ed2', source: 'e1', target: 'ent1', type: 'ENTITY', subtype: 'RELATED_TO' },
  { id: 'ed3', source: 'e1', target: 'n1', type: 'SEMANTIC', subtype: 'RELATED_TO' },
];

test('computeMemoryGraphLayout handles empty graph cleanly', () => {
  const res = computeMemoryGraphLayout([], [], 'force');
  assert.equal(res.positions.size, 0);
  assert.equal(res.degrees.size, 0);
  assert.ok(res.boundsRadius > 0);
});

test('computeMemoryGraphLayout force layout is deterministic, finite, and tracks degree', () => {
  const first = computeMemoryGraphLayout(sampleNodes, sampleEdges, 'force');
  const second = computeMemoryGraphLayout(sampleNodes, sampleEdges, 'force');

  assert.equal(first.positions.size, sampleNodes.length);
  assert.equal(first.degrees.get('e1'), 3);
  assert.equal(first.degrees.get('s1'), 0);

  for (const node of sampleNodes) {
    const p1 = first.positions.get(node.id);
    const p2 = second.positions.get(node.id);
    assert.ok(Array.isArray(p1) && p1.length === 3 && p1.every(Number.isFinite));
    assert.deepEqual(JSON.parse(JSON.stringify(p1)), JSON.parse(JSON.stringify(p2)));
  }
});

test('computeMemoryGraphLayout structure layout separates node types by vertical orbital rings', () => {
  const res = computeMemoryGraphLayout(sampleNodes, sampleEdges, 'structure');
  assert.equal(res.layerRings.length, 4);
  const yByType = new Map(res.layerRings.map((ring) => [ring.type, ring.y]));
  assert.ok(yByType.get('SESSION') > yByType.get('NARRATIVE'));
  assert.ok(yByType.get('NARRATIVE') > yByType.get('EVENT'));
  assert.ok(yByType.get('EVENT') > yByType.get('ENTITY'));

  const sPos = res.positions.get('s1');
  const entPos = res.positions.get('ent1');
  assert.ok(sPos[1] > entPos[1]);
});
