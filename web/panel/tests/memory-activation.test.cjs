const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { activationFixture, rescuedId, rescuedText } = require('./fixtures/memory-activation.cjs');

function loadTsModule(relPath, extraRequires = {}) {
  const fullPath = path.resolve(__dirname, relPath);
  const source = fs.readFileSync(fullPath, 'utf8');
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const exports = {};
  const mod = { exports };
  const context = vm.createContext({
    exports,
    module: mod,
    require: (specifier) => {
      if (specifier === '../i18n') return { t: (text, ...args) => text.replace(/\{(\d+)\}/g, (_, i) => String(args[Number(i)] ?? '')) };
      if (specifier in extraRequires) return extraRequires[specifier];
      return {};
    },
  });
  vm.runInContext(compiled, context);
  return mod.exports;
}

const modelMod = loadTsModule('../src/memory-activation/model.ts');
const timelineMod = loadTsModule('../src/memory-activation/timeline.ts');
const layoutMod = loadTsModule('../src/memory-activation/layout.ts');

test('parses a ranked anchor rescued by dialogue support', () => {
  const activation = modelMod.parseActivationPayload(activationFixture);
  assert.ok(activation);
  assert.equal(activation.seed_ids.length, 30);
  assert.equal(activation.edges.length, 18);
  assert.equal(activation.edges.filter((e) => e.hop === 1).length, 8);
  assert.equal(activation.edges.filter((e) => e.hop === 2).length, 10);
  assert.equal(activation.graph_selected_ids.length, 40);
  assert.equal(activation.support_ids.length, 48);
  assert.equal(activation.context_ids.length, 88);

  const rescued = activation.nodes.find((n) => n.id === rescuedId);
  assert.ok(rescued);
  assert.equal(rescued.dia_id, 'T44');
  assert.equal(rescued.is_seed, true);
  assert.equal(rescued.hop, 0);
  assert.equal(rescued.graph_rank, 44);
  assert.equal(rescued.in_graph_top_k, false);
  assert.equal(rescued.in_support, true);
  assert.equal(rescued.in_context, true);
  assert.ok(rescued.content.includes(rescuedText));
  assert.equal(modelMod.isRescuedSupportNode(rescued), true);

  const badges = modelMod.nodeStageSummary(rescued, activation);
  assert.ok(badges.some((b) => b.includes('起点')));
  assert.ok(badges.some((b) => b.includes('#44') && b.includes('未进 Top 40')));
  assert.ok(badges.some((b) => b.includes('原话补全进入上下文')));

  // Pure support node not present in fixture.nodes recovers original text from evidence
  const pureSupport = activation.nodes.find((n) => n.hop === null && n.in_support);
  assert.ok(pureSupport);
  assert.ok(pureSupport.content.length > 10 && pureSupport.content !== pureSupport.id);
});

test('timeline dims the excluded anchor before spotlighting it as rescued', () => {
  const activation = modelMod.parseActivationPayload(activationFixture);
  const stages = timelineMod.buildActivationStages(activation);
  assert.deepEqual(
    JSON.parse(JSON.stringify(stages.map((s) => s.id))),
    ['seeds', 'hop-1', 'hop-2', 'topk', 'support', 'final'],
  );

  const stageFrame = (id) => {
    const s = stages.find((item) => item.id === id);
    return timelineMod.evaluateActivationFrame(activation, stages, s.startMs + s.durationMs * 0.92);
  };

  assert.equal(stageFrame('seeds').nodes.get(rescuedId).role, 'seed');
  assert.equal(stageFrame('topk').nodes.get(rescuedId).role, 'dim');
  assert.equal(stageFrame('support').nodes.get(rescuedId).role, 'rescued');
  assert.equal(stageFrame('support').nodes.get(rescuedId).halo, true);
  assert.equal(stageFrame('final').nodes.get(rescuedId).role, 'rescued');
  assert.equal(stageFrame('final').nodes.get(rescuedId).halo, true);
});

test('direct-hit-only activation has zero edges and two concise stages', () => {
  const direct = modelMod.parseActivationPayload({
    activation_id: 'mact_direct_1',
    occurred_at: 1700000000,
    query: '我喜欢什么音乐',
    mode: 'direct',
    consumer: 'qwen_realtime',
    status: 'ready',
    depth: 0,
    stopping_decision: 'evidence_sufficient',
    latency_ms: 42,
    support_ms: 0,
    top_k: 3,
    graph_node_count: 10,
    graph_edge_count: 20,
    seed_ids: ['m1'],
    visited_ids: ['m1'],
    graph_selected_ids: ['m1'],
    support_ids: [],
    context_ids: ['m1'],
    nodes: [
      {
        id: 'm1',
        type: 'EVENT',
        content: '我喜欢听爵士乐',
        timestamp: null,
        source: 'chat',
        dia_id: null,
        speaker: 'user',
        hop: 0,
        score: 0.92,
        graph_rank: 1,
        is_seed: true,
        in_graph_top_k: true,
        in_support: false,
        in_context: true,
        path: ['m1'],
      },
    ],
    edges: [],
  });
  assert.equal(direct.edges.length, 0);
  const stages = timelineMod.buildActivationStages(direct);
  assert.deepEqual(JSON.parse(JSON.stringify(stages.map((s) => s.id))), ['seeds', 'final']);
});

test('layout computes finite, deterministic, layered 3D positions', () => {
  const activation = modelMod.parseActivationPayload(activationFixture);
  const a = layoutMod.computeActivationLayout(activation, [{ id: 'bg-1', type: 'EVENT', content: 'bg' }]);
  const b = layoutMod.computeActivationLayout(activation, [{ id: 'bg-1', type: 'EVENT', content: 'bg' }]);
  assert.equal(a.positions.size, activation.nodes.length);
  assert.equal(a.ambientPositions.length, 1);
  for (const [id, vec] of a.positions.entries()) {
    assert.deepEqual(vec, b.positions.get(id));
    assert.ok(vec.every((n) => Number.isFinite(n)));
  }
});
