import { useState } from 'react';
import { t } from './i18n';
import {
  admissionReasonLabels, admissionRole, admissionRoleLabels, admissionSignalLabels, admissionStatusLabels, curationStatusLabels,
  filterAdmissions, filterCurations, formatCurationValue, type AdmissionFilter, type CurationFilter,
} from './memory-curations';
import { locale } from './preferences';
import type { MemoryAdmissionRecord, MemoryCurationRecord, MemoryCurationStatus, MemoryGraph } from './types';

const filters = {
  all: '全部',
  active: '进行中',
  completed: curationStatusLabels.completed,
  failed: curationStatusLabels.failed,
} satisfies Record<CurationFilter, string>;

function formatDate(value: number): string {
  return new Date(value * 1000).toLocaleString(locale());
}

function CurationBadge({ status }: { status: MemoryCurationStatus }) {
  return <span className={`badge memory-curation-status is-${status}`}>{t(curationStatusLabels[status])}</span>;
}

function CurationChips({ row }: { row: MemoryCurationRecord }) {
  const chips = [
    row.forgotten.length > 0 && t('删除 {0} 条', row.forgotten.length),
    row.remembered_id && t('写入 1 条'),
    row.profile_changed.length > 0 && t('更新画像 {0} 项', row.profile_changed.length),
    row.profile_removed.length > 0 && t('移除画像 {0} 项', row.profile_removed.length),
  ].filter(Boolean);
  if (chips.length === 0 && row.status === 'completed') chips.push(t('无变更'));
  return chips.length > 0 && <span className="memory-structured-chips">
    {chips.map((chip) => <span className="badge" key={String(chip)}>{chip}</span>)}
  </span>;
}

export function MemoryCurationList({ graph, query, selected, onSelect }: {
  graph: MemoryGraph;
  query: string;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const [filter, setFilter] = useState<CurationFilter>('all');
  const rows = filterCurations(graph, query, filter);

  return (
    <div className="memory-structured-list">
      <section>
        <header>
          <h2>{t('后台整理记录')}</h2>
          <small>{t('{0} 条记录', rows.length)}</small>
          <div className="segmented" role="group" aria-label={t('整理状态')}>
            {(Object.keys(filters) as CurationFilter[]).map((key) => (
              <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                {t(filters[key])}
              </button>
            ))}
          </div>
        </header>
        {rows.map((row) => {
          const preview = row.error || row.reason || row.remembered_text;
          return (
            <button type="button" key={row.job_id} className="memory-structured-row"
              aria-pressed={selected === row.job_id} onClick={() => onSelect(row.job_id)}>
              <span className="memory-curation-row-meta">
                <CurationBadge status={row.status} />
                <small>{formatDate(row.created_at)}</small>
              </span>
              <strong>{row.instruction}</strong>
              <CurationChips row={row} />
              {preview && <small className="memory-curation-preview">{preview}</small>}
            </button>
          );
        })}
        {rows.length === 0 && <p>{t('没有符合条件的整理记录。')}</p>}
      </section>
    </div>
  );
}

export function MemoryCurationInspector({ record, loading, error, onClear, onSource }: {
  record?: MemoryCurationRecord;
  loading: boolean;
  error: string;
  onClear: () => void;
  onSource: (id: string) => void;
}) {
  return (
    <section className="graph-inspector is-cosmic-glass memory-structured-inspector memory-curation-inspector">
      <header>
        <h2>{t('整理详情')}</h2>
        {record && <button className="text-button" onClick={onClear}>{t('清除选择')}</button>}
      </header>
      {record ? (
        <>
          <div className="memory-structured-chips"><CurationBadge status={record.status} /></div>
          <dl className="node-fields">
            <div><dt>{t('任务 ID')}</dt><dd><code>{record.job_id}</code></dd></div>
            {record.session_id && <div><dt>{t('会话 ID')}</dt><dd><code>{record.session_id}</code></dd></div>}
            <div><dt>{t('创建时间')}</dt><dd>{formatDate(record.created_at)}</dd></div>
            {record.completed_at !== null &&
              <div><dt>{t('完成时间')}</dt><dd>{formatDate(record.completed_at)}</dd></div>}
          </dl>
          <h3>{t('触发指令')}</h3>
          <p className="inspector-content">{record.instruction}</p>
          {record.reason && <>
            <h3>{t('整理判断')}</h3>
            <p className="inspector-content">{record.reason}</p>
          </>}
          {record.forgotten.length > 0 && <>
            <h3>{t('已删除记忆')}</h3>
            <ul className="memory-curation-deleted">
              {record.forgotten.map(({ id, content }, index) => (
                <li key={`${index}:${id}`}>
                  {content && <div>{content}</div>}
                  <code>{id}</code>
                </li>
              ))}
            </ul>
          </>}
          {(record.remembered_text || record.remembered_id) && <>
            <h3>{t('新增 / 更正记忆')}</h3>
            {record.remembered_text && <p className="inspector-content">{record.remembered_text}</p>}
            {record.remembered_id && <div className="neighbor-list memory-structured-sources">
              <button type="button" disabled={loading} onClick={() => onSource(record.remembered_id)}>
                <span className="neighbor-relation">{t('来源节点')}</span>
                <code>{record.remembered_id}</code>
              </button>
            </div>}
          </>}
          {(record.profile_changed.length > 0 || record.profile_removed.length > 0) && <>
            <h3>{t('画像变更')}</h3>
            <dl className="node-fields">
              {record.profile_changed.map(({ path, value }, index) => (
                <div key={`changed:${index}:${path}`}><dt>{path}</dt><dd>{formatCurationValue(value)}</dd></div>
              ))}
              {record.profile_removed.map((path, index) => (
                <div key={`removed:${index}:${path}`}><dt>{path}</dt><dd>{t('已移除')}</dd></div>
              ))}
            </dl>
          </>}
          {record.error && <>
            <h3>{t('错误信息')}</h3>
            <p className="inspector-content"><code>{record.error}</code></p>
          </>}
          {loading && <p role="status">{t('正在载入…')}</p>}
        </>
      ) : <p>{t('选择一条整理记录查看详情。')}</p>}
      {error && <p role="alert" className="console-warning">{error}</p>}
    </section>
  );
}

function AdmissionBadges({ row }: { row: MemoryAdmissionRecord }) {
  const reason = Object.hasOwn(admissionReasonLabels, row.reason)
    ? admissionReasonLabels[row.reason] : admissionReasonLabels.unknown;
  return <span className="memory-structured-chips">
    <span className={`badge memory-curation-status is-${row.status === 'admitted' ? 'completed' : 'rejected'}`}>
      {t(admissionStatusLabels[row.status])}
    </span>
    <span className="badge">{t(admissionRoleLabels[admissionRole(row.role)])}</span>
    <span className="badge">{t(reason)}</span>
    {row.score !== null && <span className="badge">{t('得分 {0}', row.score.toFixed(2))}</span>}
  </span>;
}

export function MemoryAdmissionList({ graph, query, selected, onSelect }: {
  graph: MemoryGraph;
  query: string;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const [filter, setFilter] = useState<AdmissionFilter>('all');
  const [showRejected, setShowRejected] = useState(true);
  const rows = filterAdmissions(graph, query, filter, showRejected);
  return <div className="memory-structured-list">
    <section>
      <header>
        <h2>{t('自动准入')}</h2>
        <small>{t('{0} 条记录', rows.length)}</small>
        <div className="segmented" role="group" aria-label={t('准入状态')}>
          {(['all', 'admitted', 'rejected'] as const).map(key =>
            <button type="button" key={key} aria-pressed={filter === key}
              disabled={key === 'rejected' && !showRejected} onClick={() => setFilter(key)}>
              {t(key === 'all' ? '全部' : admissionStatusLabels[key])}
            </button>)}
        </div>
        <div className="segmented">
          <button type="button" aria-pressed={showRejected} onClick={() => {
            if (showRejected && filter === 'rejected') setFilter('all');
            setShowRejected(!showRejected);
          }}>{t('显示已拦截')}</button>
        </div>
      </header>
      {rows.map(row => <button type="button" key={row.job_id} className="memory-structured-row"
        aria-pressed={selected === row.job_id} onClick={() => onSelect(row.job_id)}>
        <AdmissionBadges row={row} />
        <strong className="memory-curation-preview">
          {row.reason === 'secret' ? t('[已拦截敏感信息]') : row.content}
        </strong>
        <small>{formatDate(row.occurred_at)}</small>
      </button>)}
      {rows.length === 0 && <p>{t('没有符合条件的准入记录。')}</p>}
    </section>
  </div>;
}

export function MemoryAdmissionInspector({ record, loading, error, onClear, onSource }: {
  record?: MemoryAdmissionRecord;
  loading: boolean;
  error: string;
  onClear: () => void;
  onSource: (id: string) => void;
}) {
  const signals = Object.entries(admissionSignalLabels).filter(([key]) => record?.signals[key] !== undefined);
  return <section className="graph-inspector is-cosmic-glass memory-structured-inspector memory-curation-inspector">
    <header>
      <h2>{t('准入详情')}</h2>
      {record && <button className="text-button" onClick={onClear}>{t('清除选择')}</button>}
    </header>
    {record ? <>
      <AdmissionBadges row={record} />
      <dl className="node-fields">
        <div><dt>{t('记录时间')}</dt><dd>{formatDate(record.occurred_at)}</dd></div>
        {record.session_id && <div><dt>{t('会话 ID')}</dt><dd><code>{record.session_id}</code></dd></div>}
      </dl>
      <h3>{t('用户原话')}</h3>
      <p className="inspector-content">
        {record.reason === 'secret' ? t('[已拦截敏感信息]') : record.content}
      </p>
      {signals.length > 0 && <>
        <h3>{t('判定信号')}</h3>
        <dl className="node-fields">
          {signals.map(([key, label]) =>
            <div key={key}><dt>{t(label)}</dt><dd>{record.signals[key].toFixed(2)}</dd></div>)}
        </dl>
      </>}
      {record.status === 'admitted' && record.memory_id && <div className="neighbor-list memory-structured-sources">
        <button type="button" disabled={loading} onClick={() => onSource(record.memory_id)}>
          <span className="neighbor-relation">{t('来源节点')}</span>
          <code>{record.memory_id}</code>
        </button>
      </div>}
      {loading && <p role="status">{t('正在载入…')}</p>}
    </> : <p>{t('选择一条准入记录查看详情。')}</p>}
    {error && <p role="alert" className="console-warning">{error}</p>}
  </section>;
}
