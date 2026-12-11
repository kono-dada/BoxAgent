import { t } from './i18n';
import { formatCurationValue } from './memory-curations';
import { type ProjectedEntityDetail, taskResultLabel } from './memory-knowledge-graph';
import { claimStatusLabels } from './memory-structured';
import type { MemoryGraph, MemoryNode, MemoryTopicCard } from './types';

type Item = { entity: ProjectedEntityDetail; card?: never } | { entity?: never; card: MemoryTopicCard };

export function MemoryKnowledgeInspector({ entity, card, title, graph, loading, error, onClear, onSource }: Item & {
  title: string;
  graph: MemoryGraph;
  loading: boolean;
  error: string;
  onClear: () => void;
  onSource: (id: string) => void;
}) {
  const sources = [...new Set(entity ? entity.sourceIds : (
    card.resolved_source_ids.length ? card.resolved_source_ids : card.source_ids
  ))];
  const contentById = new Map(graph.nodes.map(node => [node.id, node.content]));
  const aliases = entity?.aliases.filter(alias => alias !== title) ?? [];
  return <section className="graph-inspector is-cosmic-glass memory-knowledge-inspector">
    <header>
      <h2>{t(entity ? '实体' : '主题卡')}</h2>
      <button type="button" className="text-button" onClick={onClear}>{t('清除')}</button>
    </header>
    <p className="inspector-content memory-knowledge-title">{title}</p>
    {aliases.length > 0 && <>
      <h3>{t('别名')}</h3>
      <div className="memory-structured-chips">
        {aliases.map(alias => <span className="badge" key={alias}>{alias}</span>)}
      </div>
    </>}
    {entity && entity.profileFields.length > 0 && <>
      <h3>{t('用户画像')}</h3>
      <dl className="node-fields">
        {entity.profileFields.map(field =>
          <div key={field.path}><dt>{field.path}</dt><dd>{formatCurationValue(field.value)}</dd></div>)}
      </dl>
    </>}
    {entity && entity.claims.length > 0 && <>
      <h3>{t('结构化事实')}</h3>
      <ul className="memory-knowledge-items">
        {entity.claims.map(claim => <li key={claim.claim_id}>
          <span className={`badge memory-claim-status is-${claim.status}`}>{t(claimStatusLabels[claim.status])}</span>
          {claim.polarity === 'negative' && <span className="badge">{t('否定')}</span>}
          <div>{claim.subject} · {claim.predicate} · {claim.value}</div>
        </li>)}
      </ul>
    </>}
    {entity && entity.cards.length > 0 && <>
      <h3>{t('关联主题卡')}</h3>
      <ul className="memory-knowledge-items">
        {entity.cards.map(topic => <li key={topic.card_id}>
          <strong>{topic.topic}</strong>
          {topic.date && <small>{topic.date}</small>}
        </li>)}
      </ul>
    </>}
    {card && <>
      {(card.person || card.date) && <dl className="node-fields">
        {card.person && <div><dt>{t('人物')}</dt><dd>{card.person}</dd></div>}
        {card.date && <div><dt>{t('记录时间')}</dt><dd>{card.date}</dd></div>}
      </dl>}
      <p className="inspector-content">{card.summary}</p>
      {card.entities.length > 0 && <div className="memory-structured-chips">
        {[...new Set(card.entities)].map(label => <span className="badge" key={label}>{label}</span>)}
      </div>}
    </>}
    <h3>{t('来源原话')} <span>{sources.length}</span></h3>
    {sources.length > 0 ? <div className="neighbor-list memory-structured-sources">
      {sources.map(id => <button type="button" key={id} disabled={loading} onClick={() => onSource(id)}>
        <span className="neighbor-relation">{t('来源节点')}</span>
        <span title={id}>{contentById.get(id)?.slice(0, 180) || id}</span>
      </button>)}
    </div> : <p className="metadata">{t('暂无可打开的来源节点。')}</p>}
    {error && <p role="alert" className="console-warning">{error}</p>}
  </section>;
}


export function MemoryTaskResultDetails({ node, sourceIds, onSource }: {
  node: MemoryNode;
  sourceIds: string[];
  onSource: (id: string) => void;
}) {
  return <div className="memory-structured-chips">
    <span className="badge" title={String(node.metadata?.task_id ?? '')}>{t(taskResultLabel)}</span>
    {sourceIds.map(id => <button type="button" key={id}
      className="text-button" onClick={() => onSource(id)}>{t('来源请求')}</button>)}
  </div>;
}
