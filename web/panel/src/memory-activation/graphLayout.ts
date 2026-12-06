import type { MemoryEdge, MemoryNode } from '../types';

export type Vec3 = [number, number, number];

export interface StructureRing {
  type: string;
  y: number;
  radius: number;
}

export interface MemoryGraphLayout {
  positions: Map<string, Vec3>;
  degrees: Map<string, number>;
  layerRings: StructureRing[];
  boundsRadius: number;
}

const LAYER_ORDER = ['SESSION', 'NARRATIVE', 'EPISODE', 'EVENT', 'ENTITY'];

function stableHash(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export function computeMemoryGraphLayout(
  nodes: MemoryNode[],
  edges: MemoryEdge[],
  mode: 'force' | 'structure',
): MemoryGraphLayout {
  const positions = new Map<string, Vec3>();
  const degrees = new Map<string, number>();
  const layerRings: StructureRing[] = [];

  if (nodes.length === 0) {
    return { positions, degrees, layerRings, boundsRadius: 12 };
  }

  for (const node of nodes) degrees.set(node.id, 0);
  const validIds = new Set(nodes.map((n) => n.id));
  const internalEdges: MemoryEdge[] = [];
  for (const edge of edges) {
    if (!validIds.has(edge.source) || !validIds.has(edge.target)) continue;
    degrees.set(edge.source, (degrees.get(edge.source) ?? 0) + 1);
    degrees.set(edge.target, (degrees.get(edge.target) ?? 0) + 1);
    internalEdges.push(edge);
  }

  if (mode === 'structure') {
    const grouped = new Map<string, MemoryNode[]>();
    for (const node of nodes) {
      const bucket = grouped.get(node.type) ?? [];
      bucket.push(node);
      grouped.set(node.type, bucket);
    }
    const presentTypes = [...grouped.keys()].sort((a, b) => {
      const ia = LAYER_ORDER.indexOf(a);
      const ib = LAYER_ORDER.indexOf(b);
      if (ia !== -1 && ib !== -1) return ia - ib;
      if (ia !== -1) return -1;
      if (ib !== -1) return 1;
      return a.localeCompare(b);
    });
    const yStep = presentTypes.length > 1 ? Math.min(6.4, 24 / (presentTypes.length - 1)) : 0;
    const yTop = ((presentTypes.length - 1) * yStep) / 2;

    presentTypes.forEach((type, layerIdx) => {
      const group = (grouped.get(type) ?? []).slice().sort((a, b) => {
        const da = degrees.get(a.id) ?? 0;
        const db = degrees.get(b.id) ?? 0;
        if (da !== db) return db - da;
        return a.id.localeCompare(b.id);
      });
      const y = yTop - layerIdx * yStep;
      const baseRadius = Math.max(5.2, Math.min(18, 4.2 + Math.sqrt(group.length) * 2.45));
      layerRings.push({ type, y, radius: baseRadius });
      group.forEach((node, idx) => {
        if (group.length === 1) {
          positions.set(node.id, [0, y, 0]);
          return;
        }
        const ringFactor = idx < Math.max(4, Math.floor(group.length * 0.25)) && group.length > 8 ? 0.56 : 1;
        const r = baseRadius * ringFactor;
        const angle = (idx / group.length) * Math.PI * 2 + layerIdx * 0.45;
        const jitterY = (((stableHash(node.id) % 100) / 100) - 0.5) * 1.1;
        positions.set(node.id, [Math.cos(angle) * r, y + jitterY, Math.sin(angle) * r]);
      });
    });

    let boundsRadius = 11;
    for (const [x, y, z] of positions.values()) {
      const dist = Math.hypot(x, y, z);
      if (dist > boundsRadius) boundsRadius = dist;
    }
    return { positions, degrees, layerRings, boundsRadius: boundsRadius + 3.2 };
  }

  // Deterministic 3D force-directed constellation layout
  const n = nodes.length;
  const targetRadius = Math.max(9.5, Math.cbrt(n) * 3.8);
  const sorted = nodes.slice().sort((a, b) => {
    const da = degrees.get(a.id) ?? 0;
    const db = degrees.get(b.id) ?? 0;
    if (da !== db) return db - da;
    return a.id.localeCompare(b.id);
  });

  const indexById = new Map<string, number>();
  const coords = new Float64Array(n * 3);
  const vel = new Float64Array(n * 3);

  sorted.forEach((node, idx) => {
    indexById.set(node.id, idx);
    if (n === 1) {
      coords[0] = 0;
      coords[1] = 0;
      coords[2] = 0;
      return;
    }
    const deg = degrees.get(node.id) ?? 0;
    const phi = Math.acos(1 - (2 * (idx + 0.5)) / n);
    const theta = Math.PI * (1 + Math.sqrt(5)) * idx;
    const hubBias = Math.max(0.32, 1 - Math.min(0.62, deg * 0.06));
    const r = targetRadius * hubBias * (0.76 + ((stableHash(node.id) % 48) / 100));
    coords[idx * 3] = r * Math.sin(phi) * Math.cos(theta);
    coords[idx * 3 + 1] = r * Math.cos(phi) * 0.84;
    coords[idx * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
  });

  const edgePairs: Array<[number, number]> = [];
  for (const edge of internalEdges) {
    const a = indexById.get(edge.source);
    const b = indexById.get(edge.target);
    if (a !== undefined && b !== undefined && a !== b) edgePairs.push([a, b]);
  }

  const iterations = n <= 160 ? 72 : 44;
  const k = Math.max(2.6, targetRadius / Math.max(1.8, Math.cbrt(n)));
  const repulsionScale = k * k * 0.42;
  const restLength = k * 1.15;

  for (let iter = 0; iter < iterations; iter++) {
    const cooling = 1 - iter / iterations;
    const step = 0.24 * (0.35 + 0.65 * cooling);

    // Pairwise repulsion (exact for <=220 nodes; fast neighborhood stride otherwise)
    const stride = n > 220 ? Math.ceil(n / 200) : 1;
    for (let i = 0; i < n; i++) {
      const ix = coords[i * 3];
      const iy = coords[i * 3 + 1];
      const iz = coords[i * 3 + 2];
      let fx = -ix * 0.022;
      let fy = -iy * 0.025;
      let fz = -iz * 0.022;

      for (let j = i % stride; j < n; j += stride) {
        if (i === j) continue;
        const dx = ix - coords[j * 3];
        const dy = iy - coords[j * 3 + 1];
        const dz = iz - coords[j * 3 + 2];
        const distSq = dx * dx + dy * dy + dz * dz + 0.18;
        const force = (repulsionScale * stride) / distSq;
        const inv = force / Math.sqrt(distSq);
        fx += dx * inv;
        fy += dy * inv;
        fz += dz * inv;
      }
      vel[i * 3] = (vel[i * 3] + fx * step) * 0.72;
      vel[i * 3 + 1] = (vel[i * 3 + 1] + fy * step) * 0.72;
      vel[i * 3 + 2] = (vel[i * 3 + 2] + fz * step) * 0.72;
    }

    // Spring attraction along actual memory relations
    for (const [a, b] of edgePairs) {
      const dx = coords[b * 3] - coords[a * 3];
      const dy = coords[b * 3 + 1] - coords[a * 3 + 1];
      const dz = coords[b * 3 + 2] - coords[a * 3 + 2];
      const dist = Math.hypot(dx, dy, dz) + 0.01;
      const pull = ((dist - restLength) / dist) * 0.085 * step;
      vel[a * 3] += dx * pull;
      vel[a * 3 + 1] += dy * pull;
      vel[a * 3 + 2] += dz * pull;
      vel[b * 3] -= dx * pull;
      vel[b * 3 + 1] -= dy * pull;
      vel[b * 3 + 2] -= dz * pull;
    }

    for (let i = 0; i < n; i++) {
      coords[i * 3] += Math.max(-2.5, Math.min(2.5, vel[i * 3]));
      coords[i * 3 + 1] += Math.max(-2.5, Math.min(2.5, vel[i * 3 + 1]));
      coords[i * 3 + 2] += Math.max(-2.5, Math.min(2.5, vel[i * 3 + 2]));
    }
  }

  // Re-center around origin
  let cx = 0;
  let cy = 0;
  let cz = 0;
  for (let i = 0; i < n; i++) {
    cx += coords[i * 3];
    cy += coords[i * 3 + 1];
    cz += coords[i * 3 + 2];
  }
  cx /= n;
  cy /= n;
  cz /= n;

  let boundsRadius = 11;
  sorted.forEach((node, idx) => {
    const x = coords[idx * 3] - cx;
    const y = coords[idx * 3 + 1] - cy;
    const z = coords[idx * 3 + 2] - cz;
    positions.set(node.id, [x, y, z]);
    const dist = Math.hypot(x, y, z);
    if (dist > boundsRadius) boundsRadius = dist;
  });

  return { positions, degrees, layerRings, boundsRadius: boundsRadius + 3.2 };
}
