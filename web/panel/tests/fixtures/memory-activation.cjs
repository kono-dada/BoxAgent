// Synthetic replay with two accepted hops and an anchor rescued by dialogue support.
const rescuedId = 'memory-44';
const rescuedText = 'I booked a pottery class for Saturday.';
const ids = Array.from({ length: 48 }, (_, index) => 'memory-' + (index + 1));
const nodes = Object.fromEntries(ids.map((id, index) => [
  id,
  { dia_id: 'T' + (index + 1), text: 'Synthetic conversation turn ' + (index + 1) },
]));
nodes[rescuedId].text = rescuedText;

const seeds = [...ids.slice(0, 29), rescuedId];
const firstHop = ids.slice(29, 37);
const secondHop = ids.slice(37).filter((id) => id !== rescuedId);
const paths = Object.fromEntries(seeds.map((id) => [id, [id]]));

function proposals(targets, parents, relation) {
  return targets.map((target, index) => {
    const source = parents[index % parents.length];
    paths[target] = [...paths[source], target];
    return { source, target, relation, priority: 0.7 };
  });
}

const rounds = [
  { frontier: seeds, proposals: proposals(firstHop, seeds, 'entity') },
  { frontier: firstHop, proposals: proposals(secondHop, firstHop, 'semantic') },
];
const ranked = ids.slice(0, 40);
const support = [
  rescuedId,
  ...Array.from({ length: 47 }, (_, index) => 'support-' + (index + 1)),
];
const sourceOrder = [...ranked, ...support];

const activationFixture = {
  conversation: 'synthetic-activation',
  question: 'Which art class did I book?',
  occurred_at: 1700000000,
  graph_node_count: ids.length,
  graph_edge_count: 18,
  nodes,
  paths,
  rounds,
  ranked,
  scores: Object.fromEntries(ids.map((id, index) => [id, 1 - index / ids.length])),
  evidence: sourceOrder.map((id) => '[2026-12-06] [Ada] ' + (
    nodes[id]?.text ?? 'I set calendar reminders for the art workshop.'
  )).join('\n'),
  trace: {
    query_id: 'synthetic-two-hop',
    mode: 'deep',
    supporting_memory_ids: support,
    source_order: sourceOrder,
    top_k_returned: 40,
  },
};

module.exports = { activationFixture, rescuedId, rescuedText };
