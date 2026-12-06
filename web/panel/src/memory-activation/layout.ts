import type { MemoryActivation, MemoryNode } from '../types';

export type Vec3 = [number, number, number];

export interface ActivationLayout {
  positions: Map<string, Vec3>;
  ambientPositions: Array<{ id: string; position: Vec3 }>;
  boundsRadius: number;
}

function hashUnit(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 10000) / 10000;
}

function normalize(v: Vec3): Vec3 {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / len, v[1] / len, v[2] / len];
}

function sphericalPoint(index: number, total: number, radius: number, phase = 0): Vec3 {
  const safeTotal = Math.max(1, total);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const y = safeTotal === 1 ? 0.15 : 1 - ((index + 0.5) / safeTotal) * 2;
  const r = Math.sqrt(Math.max(0, 1 - y * y));
  const theta = goldenAngle * index + phase;
  return [Math.cos(theta) * r * radius, y * radius * 0.76, Math.sin(theta) * r * radius];
}

function tangentBasis(dir: Vec3): [Vec3, Vec3] {
  const up: Vec3 = Math.abs(dir[1]) < 0.88 ? [0, 1, 0] : [1, 0, 0];
  const u = normalize([
    up[1] * dir[2] - up[2] * dir[1],
    up[2] * dir[0] - up[0] * dir[2],
    up[0] * dir[1] - up[1] * dir[0],
  ]);
  const v = normalize([
    dir[1] * u[2] - dir[2] * u[1],
    dir[2] * u[0] - dir[0] * u[2],
    dir[0] * u[1] - dir[1] * u[0],
  ]);
  return [u, v];
}

export function computeActivationLayout(
  activation: MemoryActivation,
  backgroundNodes: MemoryNode[] = [],
): ActivationLayout {
  const positions = new Map<string, Vec3>();
  const parentByTarget = new Map<string, string>();
  for (const edge of activation.edges) {
    if (!parentByTarget.has(edge.target)) parentByTarget.set(edge.target, edge.source);
  }

  // Layer 0: Seeds (inner luminous cluster; higher-ranked seeds slightly closer to center)
  const seeds = activation.nodes
    .filter((n) => n.is_seed || n.hop === 0)
    .sort((a, b) => (a.graph_rank ?? 9999) - (b.graph_rank ?? 9999) || a.id.localeCompare(b.id));
  const seedRadiusBase = seeds.length <= 6 ? 4.4 : 6.4;
  seeds.forEach((node, idx) => {
    const jitter = (hashUnit(node.id) - 0.5) * 1.4;
    const rankFactor = seeds.length > 1 ? idx / (seeds.length - 1) : 0;
    const radius = seedRadiusBase + rankFactor * 2.1 + jitter * 0.4;
    positions.set(node.id, sphericalPoint(idx, seeds.length, radius, 0.35));
  });

  // Layers 1..N: Traversed hops arranged radially outward from each parent
  const maxHop = activation.nodes.reduce((m, n) => (n.hop !== null && n.hop > m ? n.hop : m), 0);
  for (let hop = 1; hop <= maxHop; hop++) {
    const layer = activation.nodes
      .filter((n) => n.hop === hop && !positions.has(n.id))
      .sort((a, b) => a.id.localeCompare(b.id));
    const siblingsByParent = new Map<string, typeof layer>();
    for (const node of layer) {
      const parentId = parentByTarget.get(node.id) || node.path[node.path.length - 2] || '';
      const group = siblingsByParent.get(parentId) || [];
      group.push(node);
      siblingsByParent.set(parentId, group);
    }

    const shellRadius = 6.8 + hop * 5.6;
    let fallbackIndex = 0;
    for (const [parentId, siblings] of siblingsByParent.entries()) {
      const parentPos = positions.get(parentId);
      if (!parentPos) {
        siblings.forEach((node) => {
          positions.set(node.id, sphericalPoint(fallbackIndex++, Math.max(1, layer.length), shellRadius, hop * 0.9));
        });
        continue;
      }
      const dir = normalize(parentPos);
      const [u, v] = tangentBasis(dir);
      siblings.forEach((node, idx) => {
        const angle = (idx / Math.max(1, siblings.length)) * Math.PI * 2 + hashUnit(node.id) * 0.8;
        const spread = siblings.length === 1 ? 1.8 : 3.2 + Math.min(2.6, siblings.length * 0.45);
        const offset: Vec3 = [
          u[0] * Math.cos(angle) * spread + v[0] * Math.sin(angle) * spread,
          u[1] * Math.cos(angle) * spread + v[1] * Math.sin(angle) * spread,
          u[2] * Math.cos(angle) * spread + v[2] * Math.sin(angle) * spread,
        ];
        const pos: Vec3 = [
          dir[0] * shellRadius + offset[0],
          dir[1] * shellRadius + offset[1],
          dir[2] * shellRadius + offset[2],
        ];
        positions.set(node.id, pos);
      });
    }
  }

  // Outer halo arc for pure dialogue-support nodes (hop === null)
  const pureSupport = activation.nodes
    .filter((n) => !positions.has(n.id))
    .sort((a, b) => a.id.localeCompare(b.id));
  const supportRadius = maxHop > 0 ? 11.2 + maxHop * 5.2 : 13.5;
  pureSupport.forEach((node, idx) => {
    const t = (idx + 0.5) / Math.max(1, pureSupport.length);
    const theta = t * Math.PI * 2 + 0.4;
    const bandY = ((idx % 5) - 2) * 1.9 + (hashUnit(node.id) - 0.5) * 0.9;
    const radial = supportRadius + (idx % 2) * 1.6;
    positions.set(node.id, [Math.cos(theta) * radial, bandY, Math.sin(theta) * radial]);
  });

  // Faint outer background starfield from MemoryGraph (non-activated nodes only)
  const ambientCandidates = backgroundNodes
    .filter((n) => !positions.has(n.id))
    .slice(0, 120);
  const ambientRadius = supportRadius + 7.5;
  const ambientPositions = ambientCandidates.map((node, idx) => ({
    id: node.id,
    position: sphericalPoint(idx, ambientCandidates.length, ambientRadius + hashUnit(node.id) * 4.0, 1.7),
  }));

  let boundsRadius = 10;
  for (const pos of positions.values()) {
    boundsRadius = Math.max(boundsRadius, Math.hypot(pos[0], pos[1], pos[2]) + 3);
  }

  return { positions, ambientPositions, boundsRadius };
}
