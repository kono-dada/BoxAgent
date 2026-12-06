import { useMemo, useState } from 'react';
import { t } from './i18n';
import { locale } from './preferences';
import {
  claimStatusLabels,
  filterStructuredMemory,
  type ClaimFilter,
  type StructuredSelection,
} from './memory-structured';
import type { MemoryClaim, MemoryGraph, OpenDetail } from './types';

const claimFilters = ['all', 'active', 'superseded'] as const;

function formatValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(formatValue).join(', ');
  if (value == null) return '';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function formatDate(value?: string | number | null): string {
  if (value == null || value === '') return '';
  if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(locale());
}

function claimDuration(claim: MemoryClaim): string {
  const from = formatDate(claim.valid_from);
  const until = formatDate(claim.valid_until);
  if (from && until) return t('{0} 至 {1}', from, until);
  if (from) return t('自 {0} 起', from);
  return until ? t('截至 {0}', until) : '';
}

function ClaimBadges({ claim }: { claim: MemoryClaim }) {
  return (
    <>
      <span className={`badge memory-claim-status is-${claim.status}`}>{t(claimStatusLabels[claim.status])}</span>
      {claim.polarity === 'negative' && <span className="badge">{t('否定')}</span>}
    </>
  );
}

export function MemoryStructuredList({ graph, query, selected, onSelect }: {
  graph: MemoryGraph;
  query: string;
  selected: StructuredSelection | null;
  onSelect: (selection: StructuredSelection) => void;
}) {
  const [status, setStatus] = useState<ClaimFilter>('all');
  const { fields, claims, cards } = useMemo(
    () => filterStructuredMemory(graph, query, status), [graph, query, status],
  );
  const isSelected = (kind: StructuredSelection['kind'], id: string) =>
    selected?.kind === kind && selected.id === id;

  return (
    <div className="memory-structured-list">
      <section>
        <header>
          <h2>{t('用户画像')}</h2>
          <small>{t('v{0} · {1} 个字段', graph.profile?.version ?? 0, fields.length)}</small>
        </header>
        {fields.map((field) => (
          <button type="button" key={field.path} className="memory-structured-row"
            aria-pressed={isSelected('profile', field.path)}
            onClick={() => onSelect({ kind: 'profile', id: field.path })}>
            <span className="badge">{field.path}</span>
            <strong>{formatValue(field.value) || t('没有文本内容')}</strong>
            <small>
              {[
                typeof field.confidence === 'number' ? t('置信度 {0}%', Math.round(field.confidence * 100)) : '',
                formatDate(field.updated_at),
                field.source_memory_ids.length === 1
                  ? t('1 条来源记忆') : t('{0} 条来源记忆', field.source_memory_ids.length),
              ].filter(Boolean).join(' · ')}
            </small>
          </button>
        ))}
        {!fields.length && <p>{t('没有可显示的画像字段。')}</p>}
      </section>
      <section>
        <header>
          <h2>{t('结构化事实')}</h2>
          <div className="segmented" role="group" aria-label={t('事实状态')}>
            {claimFilters.map((filter) => (
              <button type="button" key={filter} aria-pressed={status === filter} onClick={() => setStatus(filter)}>
                {t(filter === 'all' ? '全部' : claimStatusLabels[filter])}
              </button>
            ))}
          </div>
        </header>
        {claims.map((claim) => (
          <button type="button" key={claim.claim_id}
            className={`memory-structured-row is-${claim.status}`}
            aria-pressed={isSelected('claim', claim.claim_id)}
            onClick={() => onSelect({ kind: 'claim', id: claim.claim_id })}>
            <span className="memory-structured-chips"><ClaimBadges claim={claim} /></span>
            <strong>{claim.value}</strong>
            <small>{[claim.subject, claim.predicate, claimDuration(claim)].filter(Boolean).join(' · ')}</small>
          </button>
        ))}
        {!claims.length && <p>{t('没有符合条件的结构化事实。')}</p>}
      </section>
      <section>
        <header><h2>{t('跨会话主题卡')}</h2></header>
        {cards.map((card) => (
          <button type="button" key={card.card_id} className="memory-structured-row"
            aria-pressed={isSelected('card', card.card_id)}
            onClick={() => onSelect({ kind: 'card', id: card.card_id })}>
            <strong>{card.topic}</strong>
            {(card.person || card.date) && <small>{[card.person, formatDate(card.date)].filter(Boolean).join(' · ')}</small>}
            <span>{card.summary}</span>
            {card.entities.length > 0 && <span className="memory-structured-chips">
              {card.entities.map((entity) => <span className="badge" key={entity}>{entity}</span>)}
            </span>}
          </button>
        ))}
        {!cards.length && <p>{t('没有可显示的主题卡。')}</p>}
      </section>
    </div>
  );
}

export function MemoryStructuredInspector({ graph, selected, loading, error, onClear, onSource, show }: {
  graph: MemoryGraph;
  selected: StructuredSelection | null;
  loading: boolean;
  error: string;
  onClear: () => void;
  onSource: (id: string) => void;
  show: OpenDetail;
}) {
  const field = selected?.kind === 'profile' ? graph.profile?.fields.find(({ path }) => path === selected.id) : null;
  const claim = selected?.kind === 'claim' ? graph.claims?.find(({ claim_id }) => claim_id === selected.id) : null;
  const card = selected?.kind === 'card' ? graph.cards?.find(({ card_id }) => card_id === selected.id) : null;
  const record = field ?? claim ?? card;
  const title = field?.path ?? claim?.value ?? card?.topic ?? t('画像与事实');
  const sources = field?.source_memory_ids ?? claim?.resolved_source_ids ?? card?.resolved_source_ids ?? [];
  const nodesById = new Map(graph.nodes.map((node) => [node.id, node]));
  const claimValue = (id: string | null) => graph.claims?.find(({ claim_id }) => claim_id === id)?.value ?? id;
  const details = claim ? [
    [t('事实状态'), t(claimStatusLabels[claim.status])],
    [t('有效期'), claimDuration(claim)],
    [t('记录时间'), formatDate(claim.recorded_at)],
    [t('替代事实'), claimValue(claim.supersedes)],
    [t('被事实替代'), claimValue(claim.superseded_by)],
    [t('限定条件'), claim.qualifiers.join(', ')],
  ] : [];

  return (
    <section className="graph-inspector is-cosmic-glass memory-structured-inspector">
      <header><h2>{title}</h2>{record && <button className="text-button" onClick={onClear}>{t('清除')}</button>}</header>
      {record ? (
        <>
          {claim && <div className="memory-structured-chips"><ClaimBadges claim={claim} /></div>}
          {field && <p className="inspector-content">{formatValue(field.value) || t('没有文本内容')}</p>}
          {card && <p className="inspector-content">{card.summary}</p>}
          {details.length > 0 && <dl className="node-fields">
            {details.filter(([, value]) => value).map(([label, value]) =>
              <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
          </dl>}
          <h3>{t('来源记忆')} <span>{sources.length}</span></h3>
          {sources.length > 0 ? (
            <div className="neighbor-list memory-structured-sources">
              {sources.map((id) => (
                <button type="button" key={id} disabled={loading} onClick={() => onSource(id)}>
                  <span className="neighbor-relation">{t('来源节点')}</span>
                  <span title={id}>{nodesById.get(id)?.content.slice(0, 180) || id}</span>
                </button>
              ))}
            </div>
          ) : <p className="metadata">{t('暂无可打开的来源节点。')}</p>}
          {loading && <p role="status">{t('正在载入…')}</p>}
          <button className="text-button" onClick={(event) => show(record, title, selected?.id, event.currentTarget)}>
            {t('查看完整字段 →')}
          </button>
        </>
      ) : <p>{t('选中画像字段、事实或主题卡，查看详情和来源记忆。')}</p>}
      {error && <p role="alert" className="console-warning">{error}</p>}
    </section>
  );
}
