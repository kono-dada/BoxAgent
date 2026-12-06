import { t } from '../i18n';
import type { ActivationEdge, ActivationNode, MemoryActivation } from '../types';

export type ActivationStageKind = 'seeds' | 'hop' | 'topk' | 'support' | 'final';

export interface ActivationStage {
  id: string;
  kind: ActivationStageKind;
  hop?: number;
  label: string;
  description: string;
  startMs: number;
  durationMs: number;
}

export type NodeVisualRole = 'hidden' | 'dim' | 'seed' | 'hop' | 'topk' | 'support' | 'rescued';

export interface NodeFrameState {
  role: NodeVisualRole;
  intensity: number;
  pulse: number;
  halo: boolean;
  scaleBoost: number;
}

export interface EdgeFrameState {
  visible: boolean;
  traveling: boolean;
  progress: number;
  opacity: number;
}

export interface ActivationFrame {
  stageIndex: number;
  stage: ActivationStage;
  stageProgress: number;
  finished: boolean;
  nodes: Map<string, NodeFrameState>;
  edges: Map<string, EdgeFrameState>;
}

const clamp01 = (v: number): number => (v < 0 ? 0 : v > 1 ? 1 : v);
const easeOutCubic = (v: number): number => 1 - Math.pow(1 - clamp01(v), 3);

export function buildActivationStages(activation: MemoryActivation): ActivationStage[] {
  const edges = activation.edges;
  const hasHops = edges.length > 0;
  const hasSupport = activation.support_ids.length > 0;
  const stages: ActivationStage[] = [];
  let cursor = 0;

  if (!hasHops && !hasSupport) {
    stages.push({
      id: 'seeds',
      kind: 'seeds',
      label: t('起点命中'),
      description: t('向量与关键词直接命中 {0} 条记忆，本轮无需向外扩跳。', activation.seed_ids.length),
      startMs: cursor,
      durationMs: 900,
    });
    cursor += 900;
    stages.push({
      id: 'final',
      kind: 'final',
      label: t('进入上下文'),
      description: t('保留 {0} 条直接命中记忆送入回答上下文。', activation.context_ids.length),
      startMs: cursor,
      durationMs: 700,
    });
    return stages;
  }

  stages.push({
    id: 'seeds',
    kind: 'seeds',
    label: t('起点'),
    description: t('最先由向量与关键词激活 {0} 个起始记忆节点。', activation.seed_ids.length),
    startMs: cursor,
    durationMs: 1000,
  });
  cursor += 1000;

  const hops = [...new Set(edges.map((e) => e.hop))].sort((a, b) => a - b);
  for (const hop of hops) {
    const hopEdges = edges.filter((e) => e.hop === hop);
    stages.push({
      id: `hop-${hop}`,
      kind: 'hop',
      hop,
      label: t('第 {0} 跳', hop),
      description: t('沿真实经过的 {0} 条关系边向外激活关联记忆。', hopEdges.length),
      startMs: cursor,
      durationMs: 1250,
    });
    cursor += 1250;
  }

  if (activation.visited_ids.length > activation.graph_selected_ids.length || hasHops) {
    stages.push({
      id: 'topk',
      kind: 'topk',
      label: t('图排序 Top {0}', activation.graph_selected_ids.length),
      description: t(
        '在 {0} 个已访问节点中筛选前 {1} 条进入候选，其余节点暂时暗化。',
        activation.visited_ids.length,
        activation.graph_selected_ids.length,
      ),
      startMs: cursor,
      durationMs: 1100,
    });
    cursor += 1100;
  }

  if (hasSupport) {
    const rescuedCount = activation.nodes.filter(
      (n) => n.in_support && n.in_context && !n.in_graph_top_k && n.hop !== null,
    ).length;
    stages.push({
      id: 'support',
      kind: 'support',
      label: t('原话补全'),
      description:
        rescuedCount > 0
          ? t(
              '补入 {0} 条同会话关联原话，其中 {1} 条落选图排序的记忆被重新召回。',
              activation.support_ids.length,
              rescuedCount,
            )
          : t('从同会话相邻与主题匹配中补入 {0} 条原话证据。', activation.support_ids.length),
      startMs: cursor,
      durationMs: 1300,
    });
    cursor += 1300;
  }

  stages.push({
    id: 'final',
    kind: 'final',
    label: t('最终上下文'),
    description: t(
      '共 {0} 条证据留存送入回答（图排序 {1} · 原话补全 {2}）。',
      activation.context_ids.length,
      activation.graph_selected_ids.length,
      activation.support_ids.length,
    ),
    startMs: cursor,
    durationMs: 900,
  });

  return stages;
}

export function totalTimelineDurationMs(stages: ActivationStage[]): number {
  if (!stages.length) return 0;
  const last = stages[stages.length - 1];
  return last.startMs + last.durationMs;
}

function edgeAppearProgress(edge: ActivationEdge, stages: ActivationStage[], elapsedMs: number): EdgeFrameState {
  const stage = stages.find((s) => s.kind === 'hop' && s.hop === edge.hop);
  if (!stage) return { visible: false, traveling: false, progress: 0, opacity: 0 };
  if (elapsedMs < stage.startMs) return { visible: false, traveling: false, progress: 0, opacity: 0 };
  const local = clamp01((elapsedMs - stage.startMs) / stage.durationMs);
  const finished = elapsedMs >= totalTimelineDurationMs(stages);
  if (elapsedMs <= stage.startMs + stage.durationMs) {
    return {
      visible: true,
      traveling: true,
      progress: easeOutCubic(local),
      opacity: 0.45 + 0.5 * easeOutCubic(local),
    };
  }
  return {
    visible: true,
    traveling: false,
    progress: 1,
    opacity: finished ? 0.42 : 0.65,
  };
}

function resolveNodeState(
  node: ActivationNode,
  stages: ActivationStage[],
  stage: ActivationStage,
  stageProgress: number,
  elapsedMs: number,
): NodeFrameState {
  const hopStage =
    node.hop !== null && node.hop > 0 ? stages.find((s) => s.kind === 'hop' && s.hop === node.hop) : undefined;
  const topkStage = stages.find((s) => s.kind === 'topk');
  const supportStage = stages.find((s) => s.kind === 'support');
  const finalStage = stages.find((s) => s.kind === 'final');

  const isRescued = node.in_support && node.in_context && !node.in_graph_top_k && node.hop !== null;
  const isPureSupport = node.in_support && node.hop === null;

  // Before this node has appeared in the timeline
  if (isPureSupport) {
    if (!supportStage || elapsedMs < supportStage.startMs) {
      return { role: 'hidden', intensity: 0, pulse: 0, halo: false, scaleBoost: 0.7 };
    }
  } else if (node.hop !== null && node.hop > 0) {
    // Target node lights up as the axon impulse approaches the end of its hop
    const appearAt = hopStage ? hopStage.startMs + hopStage.durationMs * 0.48 : 0;
    if (elapsedMs < appearAt) {
      return { role: 'hidden', intensity: 0, pulse: 0, halo: false, scaleBoost: 0.7 };
    }
  }

  // Final stage: show clear final composition
  if (stage.kind === 'final' || (finalStage && elapsedMs >= finalStage.startMs)) {
    const settle = easeOutCubic(stageProgress);
    if (isRescued || isPureSupport) {
      return {
        role: isRescued ? 'rescued' : 'support',
        intensity: 0.92 + 0.08 * settle,
        pulse: isRescued ? 0.55 : 0.25,
        halo: true,
        scaleBoost: isRescued ? 1.32 : 1.08,
      };
    }
    if (node.in_graph_top_k || node.in_context) {
      return {
        role: 'topk',
        intensity: 0.88 + 0.12 * settle,
        pulse: 0.15,
        halo: false,
        scaleBoost: node.is_seed ? 1.18 : 1.08,
      };
    }
    return { role: 'dim', intensity: 0.18, pulse: 0, halo: false, scaleBoost: 0.82 };
  }

  // Support stage: ignite pure support and re-ignite rescued graph nodes!
  if (stage.kind === 'support' || (supportStage && elapsedMs >= supportStage.startMs)) {
    const enter = easeOutCubic(stageProgress);
    if (isRescued) {
      return {
        role: 'rescued',
        intensity: 0.35 + 0.65 * enter,
        pulse: 1 - Math.abs(enter - 0.5) * 1.3,
        halo: true,
        scaleBoost: 1.0 + 0.38 * enter,
      };
    }
    if (isPureSupport) {
      return {
        role: 'support',
        intensity: 0.25 + 0.75 * enter,
        pulse: 1 - Math.abs(enter - 0.5) * 1.4,
        halo: true,
        scaleBoost: 0.85 + 0.28 * enter,
      };
    }
    if (node.in_graph_top_k) {
      return { role: 'topk', intensity: 0.82, pulse: 0, halo: false, scaleBoost: 1.05 };
    }
    return { role: 'dim', intensity: 0.16, pulse: 0, halo: false, scaleBoost: 0.8 };
  }

  // Top-K stage: keep Top-K lit in emerald, dim non-Top-K visited nodes (including D7:8!)
  if (stage.kind === 'topk' || (topkStage && elapsedMs >= topkStage.startMs)) {
    const filterProgress = easeOutCubic(stageProgress);
    if (node.in_graph_top_k) {
      return {
        role: 'topk',
        intensity: 0.78 + 0.22 * filterProgress,
        pulse: 0.35 * (1 - filterProgress),
        halo: false,
        scaleBoost: 1.08,
      };
    }
    return {
      role: 'dim',
      intensity: 0.75 - 0.57 * filterProgress,
      pulse: 0,
      halo: false,
      scaleBoost: 1.0 - 0.2 * filterProgress,
    };
  }

  // Seed & Hop stages
  if (node.is_seed || node.hop === 0) {
    const appear = stage.kind === 'seeds' ? easeOutCubic(stageProgress) : 1;
    const pulse = stage.kind === 'seeds' ? clamp01(1 - stageProgress * 1.2) : 0;
    return {
      role: 'seed',
      intensity: 0.35 + 0.65 * appear,
      pulse,
      halo: false,
      scaleBoost: 0.95 + 0.25 * appear,
    };
  }

  const hopElapsed = hopStage ? clamp01((elapsedMs - hopStage.startMs - hopStage.durationMs * 0.48) / (hopStage.durationMs * 0.52)) : 1;
  const pop = easeOutCubic(hopElapsed);
  return {
    role: 'hop',
    intensity: 0.3 + 0.7 * pop,
    pulse: clamp01(1 - hopElapsed),
    halo: false,
    scaleBoost: 0.85 + 0.25 * pop,
  };
}

export function evaluateActivationFrame(
  activation: MemoryActivation,
  stages: ActivationStage[],
  elapsedMs: number,
): ActivationFrame {
  const total = totalTimelineDurationMs(stages);
  const clamped = Math.max(0, Math.min(elapsedMs, total));
  let stageIndex = stages.length - 1;
  for (let i = 0; i < stages.length; i++) {
    const s = stages[i];
    if (clamped >= s.startMs && clamped <= s.startMs + s.durationMs) {
      stageIndex = i;
      break;
    }
  }
  const stage = stages[Math.max(0, stageIndex)];
  const stageProgress = stage && stage.durationMs > 0 ? clamp01((clamped - stage.startMs) / stage.durationMs) : 1;
  const finished = clamped >= total;

  const nodes = new Map<string, NodeFrameState>();
  for (const node of activation.nodes) {
    nodes.set(node.id, resolveNodeState(node, stages, stage, stageProgress, clamped));
  }

  const edges = new Map<string, EdgeFrameState>();
  for (const edge of activation.edges) {
    edges.set(edge.id, edgeAppearProgress(edge, stages, clamped));
  }

  return { stageIndex, stage, stageProgress, finished, nodes, edges };
}
