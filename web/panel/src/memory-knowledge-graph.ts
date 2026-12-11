import type { MemoryClaim, MemoryEdge, MemoryGraph, MemoryNode, MemoryProfileField, MemoryTopicCard } from './types';

export interface ProjectedEntityDetail {
  id: string;
  label: string;
  aliases: string[];
  profileFields: MemoryProfileField[];
  claims: MemoryClaim[];
  cards: MemoryTopicCard[];
  sourceIds: string[];
  isUser: boolean;
}

export interface KnowledgeGraphProjection {
  nodes: MemoryNode[];
  edges: MemoryEdge[];
  entities: Map<string, ProjectedEntityDetail>;
  cards: Map<string, MemoryTopicCard>;
  taskSources: Map<string, string[]>;
  hasKnowledge: boolean;
}

const userId = 'kg:entity:user';
const generic = new Set(['user', 'users', 'assistant', 'system', '用户', '助手', '系统']);
const identityPaths = ['identity.name', 'identity.nickname'];
const profileRelations: Record<string, string> = {
  'identity.name': '称呼',
  'identity.nickname': '称呼',
  'preferences.music': '音乐偏好',
  preferences: '偏好',
  goals: '目标',
  relationships: '关系',
  interests: '兴趣',
  activities: '活动',
  experiences: '经历',
  constraints: '约束',
};
const claimRelations: Record<string, string> = {
  hobby: '爱好', nickname: '称呼', residence: '居住地', workplace: '公司', occupation: '职业',
  pet: '宠物', drink_preference: '饮品偏好', diet: '饮食', allergy: '过敏', relationship_status: '婚恋',
  family: '家人', device: '设备', framework: '框架', preferred_editor: '编辑器', activity: '活动',
};
export const taskResultLabel = '完成任务';
export const knowledgeRelationLabels = [...new Set([
  ...Object.values(profileRelations), ...Object.values(claimRelations), '主题', '涉及', '证据', '源于请求',
])];

function words(value: string): string {
  return value.normalize('NFKC').trim().replace(/\s+/g, ' ');
}

function normal(value: string): string {
  return words(value).toLowerCase();
}

function scalar(value: unknown): string {
  return typeof value === 'string' || typeof value === 'boolean' || typeof value === 'number'
    ? words(String(value)) : '';
}

function addSources(detail: ProjectedEntityDetail, ids: string[]) {
  detail.sourceIds = [...new Set([...detail.sourceIds, ...ids.filter(Boolean)])];
}

function refs(record: MemoryClaim | MemoryTopicCard): string[] {
  return record.resolved_source_ids.length ? record.resolved_source_ids : record.source_ids;
}

export function buildKnowledgeGraph(graph: MemoryGraph, { showEvidence }: {
  showEvidence: boolean;
}): KnowledgeGraphProjection {
  const profile = graph.profile?.fields ?? [];
  const claims = graph.claims ?? [];
  const names = [
    ...identityPaths.map(path => scalar(profile.find(field => field.path === path)?.value)),
    ...claims.filter(claim => claim.status === 'active' && claim.predicate === 'nickname'
      && ['user', '用户'].includes(normal(claim.subject))).map(claim => words(claim.value)),
  ].filter(name => name && !generic.has(normal(name)));
  const aliases = [...new Set(['user', '用户', ...names])];
  const userAliases = new Set(aliases.map(normal));
  const user: ProjectedEntityDetail = {
    id: userId, label: names[0] ? `用户 (${names[0]})` : '用户', aliases,
    profileFields: [], claims: [], cards: [], sourceIds: [], isUser: true,
  };
  const entities = new Map([[userId, user]]);
  const cards = new Map<string, MemoryTopicCard>();
  const nodes = new Map<string, MemoryNode>();
  const edges = new Map<string, MemoryEdge>();

  function entityId(value: string): string {
    const key = normal(value);
    return userAliases.has(key) ? userId : `kg:entity:${key}`;
  }

  function findEntity(value: string): ProjectedEntityDetail | undefined {
    return entities.get(entityId(value));
  }

  function attachClaim(claim: MemoryClaim, subject?: ProjectedEntityDetail, target?: ProjectedEntityDetail) {
    for (const detail of new Set([subject, target])) {
      if (!detail) continue;
      detail.claims.push(claim);
      addSources(detail, refs(claim));
    }
  }

  function entity(value: string): ProjectedEntityDetail | undefined {
    const label = words(value);
    if (!label) return undefined;
    const id = entityId(label);
    const existing = entities.get(id);
    if (existing) {
      if (!existing.aliases.includes(label)) existing.aliases.push(label);
      return existing;
    }
    const detail: ProjectedEntityDetail = {
      id, label, aliases: [label], profileFields: [], claims: [], cards: [], sourceIds: [], isUser: false,
    };
    entities.set(id, detail);
    return detail;
  }

  function edge(source: string, target: string, type: string, subtype: string) {
    if (source === target) return;
    const id = `kg:edge:${JSON.stringify([source, target, type, subtype])}`;
    edges.set(id, { id, source, target, type, subtype });
  }

  for (const field of profile) {
    const values = Array.isArray(field.value) ? field.value : [field.value];
    const segments = field.path.split('.');
    const relation = Object.hasOwn(profileRelations, field.path) ? profileRelations[field.path]
      : Object.hasOwn(profileRelations, segments[0]) ? profileRelations[segments[0]] : segments.at(-1) || field.path;
    for (const value of values) {
      const target = entity(scalar(value));
      if (!target) continue;
      if (!target.profileFields.includes(field)) target.profileFields.push(field);
      addSources(target, field.source_memory_ids);
      edge(userId, target.id, 'SEMANTIC', relation);
    }
  }

  for (const claim of claims) {
    if (claim.status !== 'active') continue;
    const subject = entity(claim.subject), target = entity(claim.value);
    attachClaim(claim, subject, target);
    if (subject && target) {
      edge(subject.id, target.id, 'SEMANTIC',
        Object.hasOwn(claimRelations, claim.predicate) ? claimRelations[claim.predicate] : claim.predicate);
    }
  }

  for (const card of graph.cards ?? []) {
    const id = `kg:card:${card.card_id}`;
    if (cards.has(id)) continue;
    cards.set(id, card);
    nodes.set(id, { id, type: 'NARRATIVE', content: card.topic, timestamp: card.date || null, source: 'consolidation' });
    const person = generic.has(normal(card.person)) ? user : (entity(card.person) ?? user);
    person.cards.push(card);
    addSources(person, refs(card));
    edge(person.id, id, 'SEMANTIC', '主题');
    for (const label of card.entities) {
      const detail = generic.has(normal(label)) ? undefined : entity(label);
      if (!detail) continue;
      if (!detail.cards.includes(card)) detail.cards.push(card);
      addSources(detail, refs(card));
      edge(id, detail.id, 'ENTITY', '涉及');
    }
  }

  for (const claim of claims) {
    if (claim.status !== 'active') attachClaim(claim, findEntity(claim.subject), findEntity(claim.value));
  }

  for (const raw of graph.nodes) {
    const labels = raw.metadata?.entities;
    if (!Array.isArray(labels)) continue;
    for (const label of labels) {
      if (typeof label !== 'string' || generic.has(normal(label))) continue;
      const detail = findEntity(label);
      if (detail) addSources(detail, [raw.id]);
    }
  }

  const rawNodes = new Map(graph.nodes.map(raw => [raw.id, raw]));
  const taskSources = new Map<string, string[]>();
  for (const raw of rawNodes.values()) {
    if (raw.type === 'EPISODE' && (raw.source === 'task_result' || raw.metadata?.source === 'task_result')) {
      nodes.set(raw.id, { ...raw, label: `${taskResultLabel} · ${raw.content}` });
      taskSources.set(raw.id, []);
    }
  }
  for (const link of graph.edges) {
    const sources = taskSources.get(link.source);
    const origin = rawNodes.get(link.target);
    if (sources && origin?.type === 'EVENT' && link.type === 'CAUSAL' && link.subtype === 'RESULT_OF') {
      if (!sources.includes(origin.id)) sources.push(origin.id);
      nodes.set(origin.id, origin);
      edge(link.source, link.target, link.type, link.subtype);
    }
  }

  const connected = new Set([...edges.values()].flatMap(({ source, target }) => [source, target]));
  for (const id of entities.keys()) {
    if (id !== userId && !connected.has(id)) {
      entities.delete(id);
      nodes.delete(id);
    }
  }

  const hasKnowledge = entities.size > 1 || cards.size > 0 || taskSources.size > 0
    || user.profileFields.length > 0 || user.claims.length > 0;
  if (!hasKnowledge) return {
    nodes: [...rawNodes.values()],
    edges: [...new Map(graph.edges.map(raw => [
      JSON.stringify([raw.source, raw.target, raw.type, raw.subtype ?? '']), raw,
    ])).values()],
    entities, cards, taskSources, hasKnowledge,
  };
  for (const detail of entities.values()) {
    nodes.set(detail.id, { id: detail.id, type: 'ENTITY', content: detail.label });
  }
  if (showEvidence) {
    const rawIds = new Set(graph.nodes.map(raw => raw.id));
    for (const raw of rawNodes.values()) if (!nodes.has(raw.id)) nodes.set(raw.id, raw);
    for (const detail of entities.values()) {
      for (const id of detail.sourceIds) if (rawIds.has(id)) edge(id, detail.id, 'ENTITY', '证据');
    }
    for (const [cardId, card] of cards) {
      for (const id of refs(card)) if (rawIds.has(id)) edge(id, cardId, 'ENTITY', '证据');
    }
  }
  return { nodes: [...nodes.values()], edges: [...edges.values()], entities, cards, taskSources, hasKnowledge };
}
