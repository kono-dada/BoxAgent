import { t } from '../i18n';
import type { ActivationEdge, ActivationNode, MemoryActivation, RecordData } from '../types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function asOptionalString(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null;
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function asOptionalNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of value) {
    if (typeof item === 'string' && item && !seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function parseNode(raw: unknown): ActivationNode | null {
  if (!isRecord(raw)) return null;
  const id = asString(raw.id);
  if (!id) return null;
  const metadata = isRecord(raw.metadata) ? (raw.metadata as RecordData) : undefined;
  return {
    id,
    type: asString(raw.type, 'EVENT'),
    content: asString(raw.content),
    timestamp: asOptionalString(raw.timestamp),
    source: asOptionalString(raw.source),
    dia_id: asOptionalString(raw.dia_id),
    speaker: asOptionalString(raw.speaker),
    hop: typeof raw.hop === 'number' && Number.isFinite(raw.hop) ? raw.hop : null,
    score: asOptionalNumber(raw.score),
    graph_rank: typeof raw.graph_rank === 'number' && Number.isFinite(raw.graph_rank) ? raw.graph_rank : null,
    is_seed: Boolean(raw.is_seed),
    in_graph_top_k: Boolean(raw.in_graph_top_k),
    in_support: Boolean(raw.in_support),
    in_context: Boolean(raw.in_context),
    path: asStringList(raw.path),
    ...(metadata ? { metadata } : {}),
  };
}

function parseEdge(raw: unknown): ActivationEdge | null {
  if (!isRecord(raw)) return null;
  const id = asString(raw.id);
  const source = asString(raw.source);
  const target = asString(raw.target);
  if (!id || !source || !target) return null;
  return {
    id,
    source,
    target,
    relation: asString(raw.relation, 'semantic').toLowerCase(),
    hop: Math.max(1, Math.round(asNumber(raw.hop, 1))),
    score: asOptionalNumber(raw.score),
  };
}

function parseEvidenceLine(line: string): { timestamp: string | null; speaker: string | null; content: string } {
  let rest = line.trim();
  let timestamp: string | null = null;
  let speaker: string | null = null;
  const dateMatch = rest.match(/^\[(\d{4}-\d{2}-\d{2}[^\]]*)\]\s*(.*)$/);
  if (dateMatch) {
    timestamp = dateMatch[1];
    rest = dateMatch[2];
  }
  const speakerMatch = rest.match(/^\[([^\]]+)\]\s*(.*)$/);
  if (speakerMatch) {
    speaker = speakerMatch[1];
    rest = speakerMatch[2];
  }
  return {
    timestamp,
    speaker,
    content: speaker ? `[${speaker}]: ${rest}` : rest,
  };
}

function parseMeasurementFixture(raw: Record<string, unknown>): MemoryActivation | null {
  if (!Array.isArray(raw.rounds) || !isRecord(raw.nodes) || !isRecord(raw.scores) || !isRecord(raw.paths)) {
    return null;
  }
  const trace = isRecord(raw.trace) ? raw.trace : {};
  const rounds = raw.rounds.filter(isRecord);
  const seedIds = rounds.length > 0 ? asStringList(rounds[0].frontier) : [];
  const seedSet = new Set(seedIds);

  const scoresMap = new Map<string, number>();
  for (const [id, val] of Object.entries(raw.scores)) {
    if (typeof val === 'number' && Number.isFinite(val)) scoresMap.set(id, val);
  }
  const visitedIds = [...scoresMap.keys()].sort((a, b) => {
    const diff = (scoresMap.get(b) ?? 0) - (scoresMap.get(a) ?? 0);
    return diff !== 0 ? diff : a.localeCompare(b);
  });
  const rankMap = new Map<string, number>();
  visitedIds.forEach((id, idx) => rankMap.set(id, idx + 1));

  const pathsMap = new Map<string, string[]>();
  for (const [id, pathVal] of Object.entries(raw.paths)) {
    const steps = asStringList(pathVal);
    if (steps.length) pathsMap.set(id, steps);
  }

  const edges: ActivationEdge[] = [];
  const seenEdge = new Set<string>();
  rounds.forEach((round, roundIdx) => {
    const hop = roundIdx + 1;
    const proposals = Array.isArray(round.proposals) ? round.proposals : [];
    for (let i = 0; i < proposals.length; i++) {
      const prop = proposals[i];
      if (!isRecord(prop)) continue;
      const source = asString(prop.source);
      const target = asString(prop.target);
      if (!source || !target) continue;
      const targetPath = pathsMap.get(target);
      if (!targetPath || targetPath.length !== hop + 1 || targetPath[hop - 1] !== source) continue;
      const key = `${hop}:${source}->${target}`;
      if (seenEdge.has(key)) continue;
      seenEdge.add(key);
      edges.push({
        id: `edge_${hop}_${i}_${source}_${target}`,
        source,
        target,
        relation: asString(prop.relation, 'semantic').toLowerCase(),
        hop,
        score: asOptionalNumber(prop.priority),
      });
    }
  });

  const graphSelectedIds = asStringList(raw.ranked);
  const supportIds = asStringList(trace.supporting_memory_ids);
  const sourceOrder = asStringList(trace.source_order);
  const contextIds = sourceOrder.length ? sourceOrder : [...new Set([...graphSelectedIds, ...supportIds])];

  const evidenceLines = asString(raw.evidence)
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && line !== '…');
  const evidenceById = new Map<string, { timestamp: string | null; speaker: string | null; content: string }>();
  if (evidenceLines.length === sourceOrder.length) {
    sourceOrder.forEach((id, idx) => {
      evidenceById.set(id, parseEvidenceLine(evidenceLines[idx]));
    });
  }

  const anchorDias = asStringList(trace.anchor_dia_ids);
  const allDias = Array.isArray(trace.retrieved_dia_ids)
    ? trace.retrieved_dia_ids.filter((item): item is string => typeof item === 'string')
    : [];
  const supportDiaMap = new Map<string, string>();
  if (anchorDias.length > 0 && allDias.length >= anchorDias.length + supportIds.length) {
    const tail = allDias.slice(anchorDias.length);
    supportIds.forEach((id, idx) => {
      if (tail[idx]) supportDiaMap.set(id, tail[idx]);
    });
  }

  const topKSet = new Set(graphSelectedIds);
  const supportSet = new Set(supportIds);
  const contextSet = new Set(contextIds);
  const edgeHop = new Map<string, number>();
  for (const edge of edges) edgeHop.set(edge.target, edge.hop);

  const rawNodes = raw.nodes;
  const allIds = [
    ...new Set([
      ...seedIds,
      ...visitedIds,
      ...graphSelectedIds,
      ...supportIds,
      ...contextIds,
      ...Object.keys(rawNodes),
    ]),
  ];

  const nodes: ActivationNode[] = allIds.map((id) => {
    const entry = isRecord(rawNodes[id]) ? rawNodes[id] : null;
    const recovered = evidenceById.get(id);
    const text = asString(entry?.text) || recovered?.content || id;
    const diaId = asOptionalString(entry?.dia_id) || supportDiaMap.get(id) || null;
    const speakerMatch = text.match(/^\[([^\]]+)\]:/);
    const speaker = recovered?.speaker || (speakerMatch ? speakerMatch[1] : null);
    const path = pathsMap.get(id) || (seedSet.has(id) ? [id] : []);
    const hop = seedSet.has(id)
      ? 0
      : edgeHop.get(id) ?? (path.length ? Math.max(0, path.length - 1) : rankMap.has(id) ? 0 : null);
    return {
      id,
      type: 'EVENT',
      content: text,
      timestamp: recovered?.timestamp ?? null,
      source: asOptionalString(raw.conversation),
      dia_id: diaId,
      speaker,
      hop,
      score: scoresMap.get(id) ?? null,
      graph_rank: rankMap.get(id) ?? null,
      is_seed: seedSet.has(id),
      in_graph_top_k: topKSet.has(id),
      in_support: supportSet.has(id),
      in_context: contextSet.has(id),
      path,
      metadata: {
        ...(diaId ? { dia_id: diaId } : {}),
        ...(speaker ? { speaker } : {}),
      },
    };
  });

  return {
    activation_id: asString(raw.activation_id) || `fixture_${asString(trace.query_id, 'conv26_q23')}`,
    occurred_at: asNumber(raw.occurred_at, Date.now() / 1000),
    query: asString(raw.question),
    mode: asString(trace.mode, 'deep'),
    consumer: 'fixture',
    status: nodes.length ? 'ready' : 'empty',
    depth: asNumber(trace.retrieval_depth, edges.reduce((m, e) => Math.max(m, e.hop), 0)),
    stopping_decision: asString(trace.stopping_decision),
    latency_ms: Math.round(asNumber(trace.latency_seconds) * 1000 * 100) / 100,
    support_ms: Math.round(asNumber(trace.support_seconds) * 1000 * 100) / 100,
    top_k: asNumber(trace.top_k_returned, graphSelectedIds.length),
    graph_node_count: asNumber(raw.graph_node_count, nodes.length),
    graph_edge_count: asNumber(raw.graph_edge_count, edges.length),
    seed_ids: seedIds,
    visited_ids: visitedIds,
    graph_selected_ids: graphSelectedIds,
    support_ids: supportIds,
    context_ids: contextIds,
    nodes,
    edges,
  };
}

export function parseActivationPayload(raw: unknown): MemoryActivation | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.activation_id === 'string' && Array.isArray(raw.nodes)) {
    const nodes = raw.nodes.map(parseNode).filter((n): n is ActivationNode => n !== null);
    const nodeIds = new Set(nodes.map((n) => n.id));
    const edges = (Array.isArray(raw.edges) ? raw.edges : [])
      .map(parseEdge)
      .filter((e): e is ActivationEdge => e !== null && nodeIds.has(e.source) && nodeIds.has(e.target));
    return {
      activation_id: raw.activation_id,
      occurred_at: asNumber(raw.occurred_at, Date.now() / 1000),
      query: asString(raw.query),
      mode: asString(raw.mode, 'deep'),
      consumer: asString(raw.consumer, 'recall'),
      status: asString(raw.status, nodes.length ? 'ready' : 'empty'),
      depth: asNumber(raw.depth, 0),
      stopping_decision: asString(raw.stopping_decision),
      latency_ms: asNumber(raw.latency_ms, 0),
      support_ms: asNumber(raw.support_ms, 0),
      top_k: asNumber(raw.top_k, 5),
      graph_node_count: asNumber(raw.graph_node_count, nodes.length),
      graph_edge_count: asNumber(raw.graph_edge_count, edges.length),
      seed_ids: asStringList(raw.seed_ids),
      visited_ids: asStringList(raw.visited_ids),
      graph_selected_ids: asStringList(raw.graph_selected_ids),
      support_ids: asStringList(raw.support_ids),
      context_ids: asStringList(raw.context_ids),
      nodes,
      edges,
    };
  }
  return parseMeasurementFixture(raw);
}

export function isRescuedSupportNode(node: ActivationNode): boolean {
  return node.in_support && node.in_context && !node.in_graph_top_k && node.hop !== null;
}

export function nodeStageSummary(node: ActivationNode, activation: MemoryActivation): string[] {
  const badges: string[] = [];
  if (node.is_seed || node.hop === 0) {
    badges.push(t('起点（第 0 跳）'));
  } else if (node.hop !== null && node.hop > 0) {
    badges.push(t('第 {0} 跳扩展', node.hop));
  }

  if (node.graph_rank !== null) {
    if (node.in_graph_top_k) {
      badges.push(t('图排序 #{0} / {1}（进入 Top {2}）', node.graph_rank, activation.visited_ids.length, activation.top_k));
    } else {
      badges.push(t('图排序 #{0} / {1}（未进 Top {2}）', node.graph_rank, activation.visited_ids.length, activation.top_k));
    }
  }

  if (isRescuedSupportNode(node)) {
    badges.push(t('原话补全进入上下文'));
  } else if (node.in_support && node.in_context) {
    badges.push(t('原话补全证据'));
  } else if (node.in_context) {
    badges.push(t('进入最终上下文'));
  } else {
    badges.push(t('仅经过未入上下文'));
  }
  return badges;
}
