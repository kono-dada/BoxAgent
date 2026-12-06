import { t } from './i18n';
import type { MemoryGraph } from './types';

export type ClaimFilter = 'all' | 'active' | 'superseded';
export const claimStatusLabels = { active: '生效中', superseded: '已更替', retracted: '已撤回' } as const;
export type StructuredSelection = {
  kind: 'profile' | 'claim' | 'card';
  id: string;
};

export function filterStructuredMemory(graph: MemoryGraph, query: string, status: ClaimFilter) {
  const needle = query.trim().toLowerCase();
  const matches = (...fields: unknown[]) =>
    !needle || fields.some((value) =>
      (typeof value === 'string' ? value : JSON.stringify(value) ?? '').toLowerCase().includes(needle));
  return {
    fields: (graph.profile?.fields ?? []).filter(({ path, value }) => matches(path, value)),
    claims: (graph.claims ?? []).filter((claim) =>
      (status === 'all' || claim.status === status) &&
      matches(claim.subject, claim.predicate, claim.value, claim.status, t(claimStatusLabels[claim.status]))),
    cards: (graph.cards ?? []).filter((card) => matches(card.topic, card.person, card.summary, card.entities)),
  };
}

export function withoutDeletedMemory(graph: MemoryGraph, deleted: ReadonlySet<string>): MemoryGraph {
  const untouched = (sources: string[]) => sources.every((id) => !deleted.has(id));
  return {
    ...graph,
    nodes: graph.nodes.filter(({ id }) => !deleted.has(id)),
    edges: graph.edges.filter(({ source, target }) => !deleted.has(source) && !deleted.has(target)),
    // A record with other surviving sources may return after the backend refresh.
    profile: graph.profile && {
      ...graph.profile,
      fields: graph.profile.fields.filter(({ source_memory_ids }) => untouched(source_memory_ids)),
    },
    claims: graph.claims?.filter(({ resolved_source_ids }) => untouched(resolved_source_ids)),
    cards: graph.cards?.filter(({ resolved_source_ids }) => untouched(resolved_source_ids)),
    statistics: undefined,
  };
}
