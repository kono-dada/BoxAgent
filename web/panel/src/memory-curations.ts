import type {
  MemoryAdmissionRecord, MemoryAdmissionRole, MemoryAdmissionStatus, MemoryCurationRecord, MemoryCurationStatus, MemoryGraph,
} from './types';

export const curationStatusLabels = {
  queued: '排队中',
  running: '整理中',
  completed: '已完成',
  failed: '失败',
} satisfies Record<MemoryCurationStatus, string>;

export type CurationFilter = 'all' | 'active' | 'completed' | 'failed';

const phase: Record<MemoryCurationStatus, number> = { queued: 0, running: 1, completed: 2, failed: 2 };

export function mergeCurations(
  records: MemoryCurationRecord[] | undefined,
  incoming: MemoryCurationRecord[] | undefined,
): MemoryCurationRecord[] | undefined {
  if (!incoming) return records;
  const latest = new Map(records?.map((row) => [row.job_id, row]));
  for (const row of incoming) {
    const current = latest.get(row.job_id);
    if (!current || current.updated_at < row.updated_at
        || (current.updated_at === row.updated_at && phase[current.status] <= phase[row.status])) {
      latest.set(row.job_id, row);
    }
  }
  return [...latest.values()].sort((left, right) =>
    right.created_at - left.created_at || (right.job_id > left.job_id ? 1 : -1),
  ).slice(0, 100);
}

export function upsertCuration(
  records: MemoryCurationRecord[] | undefined, incoming: MemoryCurationRecord,
): MemoryCurationRecord[] {
  return mergeCurations(records, [incoming]) ?? [incoming];
}

export function formatCurationValue(value: unknown): string {
  if (value == null) return '';
  if (typeof value !== 'object') return String(value);
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return '';
  }
}

export function filterCurations(graph: MemoryGraph, query: string, filter: CurationFilter): MemoryCurationRecord[] {
  const needle = query.trim().toLowerCase();
  return (graph.curations ?? []).filter((row) => {
    if (filter === 'active' && row.status !== 'queued' && row.status !== 'running') return false;
    if ((filter === 'completed' || filter === 'failed') && row.status !== filter) return false;
    if (!needle) return true;
    return [
      row.instruction, row.reason, row.error, row.status, curationStatusLabels[row.status], row.job_id,
      row.session_id, row.remembered_text, row.remembered_id, ...row.profile_removed,
      ...row.forgotten.flatMap(({ id, content }) => [id, content]),
      ...row.profile_changed.flatMap(({ path, value }) => [path, formatCurationValue(value)]),
    ].some((text) => text.toLowerCase().includes(needle));
  });
}

function record(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function timestamp(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function parseCurationPayload(raw: unknown): MemoryCurationRecord | null {
  if (!record(raw) || typeof raw.job_id !== 'string' || !raw.job_id.trim()
      || typeof raw.status !== 'string' || !Object.hasOwn(curationStatusLabels, raw.status)
      || !timestamp(raw.created_at) || !timestamp(raw.updated_at)
      || (raw.completed_at !== null && !timestamp(raw.completed_at))) return null;
  if (!['instruction', 'session_id', 'reason', 'remembered_id', 'remembered_text', 'error']
    .every((key) => typeof raw[key] === 'string')) return null;
  if (!Array.isArray(raw.forgotten) || !raw.forgotten.every((item) =>
    record(item) && typeof item.id === 'string' && typeof item.content === 'string',
  )) return null;
  if (!Array.isArray(raw.profile_changed) || !raw.profile_changed.every((item) =>
    record(item) && typeof item.path === 'string' && Object.hasOwn(item, 'value'),
  )) return null;
  if (!Array.isArray(raw.profile_removed) || !raw.profile_removed.every((path) => typeof path === 'string'))
    return null;
  return raw as unknown as MemoryCurationRecord;
}

export const admissionStatusLabels = {
  admitted: '已放行',
  rejected: '已拦截',
} satisfies Record<MemoryAdmissionStatus, string>;

export const admissionRoleLabels = {
  user: '用户', assistant: '助手', task: '任务结果',
} satisfies Record<MemoryAdmissionRole, string>;

export function admissionRole(value: unknown): MemoryAdmissionRole {
  return value === 'assistant' || value === 'task' ? value : 'user';
}

export const admissionReasonLabels: Record<string, string> = {
  admitted: '长期记忆', explicit: '显式记住', deduplicated: '同源更新',
  one_off_request: '一次性指令', current_only: '当前闲聊 / 提问', duplicate: '重复记忆',
  task_result: '已完成的执行结果', assistant_admitted: '有依据的助手回复',
  assistant_chitchat: '闲聊或确认', assistant_uncertain: '不确定、拒绝或临时错误',
  assistant_redundant: '重复用户原话', assistant_low_value: '回复缺少有效信息',
  assistant_gate_rejected: '回复未达到准入标准',
  low_score: '综合分不足', secret: '敏感信息拦截', write_disabled: '写入关闭', unknown: '原因未记录',
};

export const admissionSignalLabels: Record<string, string> = {
  recallable_evidence: '记忆价值', one_off_request: '一次性指令', current_only: '当前状态 / 提问',
  redundancy: '重复度', factual_evidence: '事实证据', grounded: '依据充分度',
  future_utility: '未来用途', substantive: '实质内容', chitchat: '闲聊', uncertain: '不确定或拒绝',
};

export type AdmissionFilter = 'all' | MemoryAdmissionStatus;

export function parseAdmissionPayload(raw: unknown): MemoryAdmissionRecord | null {
  if (!record(raw) || typeof raw.job_id !== 'string' || !raw.job_id.trim()
      || (raw.status !== 'admitted' && raw.status !== 'rejected')
      || !timestamp(raw.occurred_at) || (raw.score !== null && !timestamp(raw.score))
      || !['session_id', 'source_event_id', 'memory_id', 'content', 'reason']
        .every(key => typeof raw[key] === 'string')
      || !record(raw.signals) || !Object.values(raw.signals).every(timestamp)) return null;
  const parsed = raw as unknown as MemoryAdmissionRecord;
  return parsed.role === admissionRole(parsed.role) ? parsed : { ...parsed, role: admissionRole(parsed.role) };
}

export function mergeAdmissions(
  records: MemoryAdmissionRecord[] | undefined,
  incoming: MemoryAdmissionRecord[] | undefined,
): MemoryAdmissionRecord[] | undefined {
  if (!incoming) return records;
  const latest = new Map(records?.map(row => [row.job_id, row]));
  for (const row of incoming) {
    const current = latest.get(row.job_id);
    if (!current || row.occurred_at >= current.occurred_at) latest.set(row.job_id, row);
  }
  return [...latest.values()].sort((left, right) =>
    right.occurred_at - left.occurred_at || (right.job_id > left.job_id ? 1 : -1),
  ).slice(0, 100);
}

export function upsertAdmission(
  records: MemoryAdmissionRecord[] | undefined, incoming: MemoryAdmissionRecord,
): MemoryAdmissionRecord[] {
  return mergeAdmissions(records, [incoming]) ?? [incoming];
}

export function filterAdmissions(
  graph: MemoryGraph, query: string, filter: AdmissionFilter, showRejected: boolean,
): MemoryAdmissionRecord[] {
  const needle = query.trim().toLowerCase();
  return (graph.admissions ?? []).filter(row =>
    (showRejected || row.status === 'admitted')
    && (filter === 'all' || row.status === filter)
    && [row.content, row.reason, admissionReasonLabels[row.reason], row.status,
      admissionStatusLabels[row.status], admissionRole(row.role), admissionRoleLabels[admissionRole(row.role)],
      row.session_id, row.source_event_id, row.memory_id]
      .some(value => typeof value === 'string' && value.toLowerCase().includes(needle)),
  );
}
