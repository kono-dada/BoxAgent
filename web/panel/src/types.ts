export type RecordData = Record<string, unknown>;
export interface Entry {
  seq: number;
  category: string;
  label: string;
  role?: string;
  tokens: number;
  preview: string;
  time?: number;
  referencePart?: string;
}
export interface ReferencePacket {
  entry: Entry;
  parts: { category: string; tokens: number; preview: string }[];
}
export interface Composition {
  key: string;
  label: string;
  tokens: number;
  count: number;
  percent: number;
}
export interface RequestSnapshot {
  seq: number;
  time: number;
  entries: number[];
  added: number[];
  removed: number[];
}
export interface Turn {
  index: number;
  started_at: number;
  user: string;
  response_ms: number | null;
  assistant_ms: number | null;
  tool_calls: string[];
  memory: { status: string; late?: boolean } | null;
}
export interface ContextSnapshot {
  status: string;
  message?: string;
  session_id: string;
  model: string;
  runtime: string;
  generation: number;
  generation_started_at?: number;
  totals: { tokens: number; entries: number };
  entries: Entry[];
  provider_entries: Entry[];
  reference_packets?: Record<string, ReferencePacket>;
  composition: Composition[];
  requests: RequestSnapshot[];
  turns: Turn[];
  delete_ack_count: number;
  expired_count: number;
}
export interface TimelineEvent {
  seq: number;
  type: string;
  time: number;
  data: RecordData;
}
export interface MemoryNode {
  id: string;
  label?: string;
  type: string;
  content: string;
  timestamp?: string | null;
  source?: string;
  metadata?: RecordData;
}
export interface MemoryEdge {
  id: string;
  source: string;
  target: string;
  type: string;
  subtype?: string;
}
export interface MemoryProfileField {
  path: string;
  value: unknown;
  confidence?: number | null;
  updated_at?: number | null;
  source_memory_ids: string[];
}
export interface MemoryProfileSnapshot {
  version: number;
  fields: MemoryProfileField[];
}
export interface MemoryClaim {
  claim_id: string;
  scope: string;
  subject: string;
  predicate: string;
  value: string;
  qualifiers: string[];
  polarity: 'positive' | 'negative';
  status: 'active' | 'superseded' | 'retracted';
  valid_from: string;
  valid_until: string;
  recorded_at: string;
  supersedes: string | null;
  superseded_by: string | null;
  source_ids: string[];
  resolved_source_ids: string[];
}
export interface MemoryTopicCard {
  card_id: string;
  scope: string;
  session_id: string;
  date: string;
  topic: string;
  person: string;
  summary: string;
  entities: string[];
  source_ids: string[];
  resolved_source_ids: string[];
}

export type MemoryCurationStatus = 'queued' | 'running' | 'completed' | 'failed';

export type MemoryAdmissionStatus = 'admitted' | 'rejected';
export type MemoryAdmissionRole = 'user' | 'assistant' | 'task';

export interface MemoryAdmissionRecord {
  job_id: string;
  status: MemoryAdmissionStatus;
  role?: MemoryAdmissionRole;
  occurred_at: number;
  session_id: string;
  source_event_id: string;
  memory_id: string;
  content: string;
  score: number | null;
  reason: string;
  signals: Record<string, number>;
}

export interface MemoryCurationForgotten {
  id: string;
  content: string;
}

export interface MemoryCurationProfileChange {
  path: string;
  value: unknown;
}

export interface MemoryCurationRecord {
  job_id: string;
  status: MemoryCurationStatus;
  instruction: string;
  session_id: string;
  created_at: number;
  updated_at: number;
  completed_at: number | null;
  reason: string;
  forgotten: MemoryCurationForgotten[];
  remembered_id: string;
  remembered_text: string;
  profile_changed: MemoryCurationProfileChange[];
  profile_removed: string[];
  error: string;
}

export interface MemoryGraph {
  nodes: MemoryNode[];
  edges: MemoryEdge[];
  profile?: MemoryProfileSnapshot;
  claims?: MemoryClaim[];
  cards?: MemoryTopicCard[];
  curations?: MemoryCurationRecord[];
  admissions?: MemoryAdmissionRecord[];
  statistics?: {
    node_count: number;
    edge_count: number;
    matched_count?: number;
    claim_count?: number;
    active_claim_count?: number;
    card_count?: number;
    curation_count?: number;
    admission_count?: number;
  };
}
export interface ActivationNode {
  id: string;
  type: string;
  content: string;
  timestamp: string | null;
  source: string | null;
  dia_id: string | null;
  speaker: string | null;
  hop: number | null;
  score: number | null;
  graph_rank: number | null;
  is_seed: boolean;
  in_graph_top_k: boolean;
  in_support: boolean;
  in_context: boolean;
  path: string[];
  metadata?: RecordData;
}
export interface ActivationEdge {
  id: string;
  source: string;
  target: string;
  relation: string;
  hop: number;
  score: number | null;
}
export interface MemoryActivation {
  activation_id: string;
  occurred_at: number;
  query: string;
  mode: string;
  consumer: string;
  status: string;
  depth: number;
  stopping_decision: string;
  latency_ms: number;
  support_ms: number;
  top_k: number;
  graph_node_count: number;
  graph_edge_count: number;
  seed_ids: string[];
  visited_ids: string[];
  graph_selected_ids: string[];
  support_ids: string[];
  context_ids: string[];
  nodes: ActivationNode[];
  edges: ActivationEdge[];
}
export interface Bridge {
  request<T = unknown>(method: string, params?: RecordData): Promise<T>;
}
export type OpenDetail = (
  value: unknown,
  title: string,
  meta?: string,
  trigger?: HTMLElement,
) => void;

export interface Session {
  session_id: string;
  title: string;
  updated_at: number;
  archived?: boolean;
}
export interface ProductMessage {
  type: string;
  sequence: number;
  interaction_id?: string;
  task_id?: string;
  status?: string;
  event_id?: string;
  role?: string;
  content?: string;
  occurred_at?: number;
  session_id?: string;
  data?: Record<string, unknown>;
}
export interface WebReference {
  title: string;
  url: string;
  published_at: string | null;
  site_name: string | null;
  read_status: 'not_read' | 'reading' | 'read' | 'unavailable';
}
export interface WebResearchView {
  session_id: string;
  interaction_id: string;
  stage: 'searching' | 'reading' | 'ready' | 'empty' | 'failed' | 'cancelled';
  query: string;
  requested_version: string;
  message: string;
  retrieved_at: string;
  sources: WebReference[];
}
export interface SessionMessages {
  session_id: string;
  sessions: Session[];
  events: ProductMessage[];
}
export interface RuntimeState {
  session_id?: string;
  session_title?: string;
  speaking?: boolean;
  user_speaking?: boolean;
  user_text?: string;
  assistant_text?: string;
  web_research?: WebResearchView | null;
  task_id?: string;
  task_started_at?: number;
  task_goal?: string;
  task_queue?: { task_id: string; goal: string }[];
  task_ended_at?: number;
  task_activity_at?: number;
  game_news_text?: string;
  game_news_url?: string;
  game_companion_available?: boolean;
  game_companion_enabled?: boolean;
  companion_speech_muted?: boolean;
  notification_id?: string;
  notification_text?: string;
  notification_unread?: boolean;
  revision?: number;
  context_app?: string;
  context_at?: number;
  voice?: string;
  camera_status?: 'off' | 'starting' | 'waiting' | 'active' | 'error';
  task?: string;
  task_text?: string;
  approval?: string;
  error?: string;
  context_enabled?: boolean;
  context_status?: string;
  context_text?: string;
  lol_companion_enabled?: boolean;
  lol_companion_status?: string;
  lol_companion_text?: string;
}
export interface Avatar {
  id: string;
  name: string;
  description?: string;
}
export interface CameraSnapshot {
  status: 'off' | 'starting' | 'on';
  error: string;
}
export type StageBackground = 'purple' | 'pink';

export interface AvatarSnapshot {
  displays?: { id: string; label: string; primary: boolean }[];
  pet_display_id?: string;
  selected_display_id?: string | null;
  display_profile?: 'desktop' | 'hardware';
  active_display_profile?: 'desktop' | 'hardware';
  stage_background?: StageBackground;
  chat_dock_edge?: 'left' | 'right';
  separate_windows?: boolean;
  tasks_expanded?: boolean;
  tasks_pinned?: boolean;
  chat_pinned?: boolean;
  game_dock_open?: boolean;
  game_dock_game?: "lol" | "wuwa";
  avatar_portrait?: string;
  appearance?: string;
  appearance_ready?: boolean;
  appearance_error?: string;
  switching?: boolean;
  feedback?: string;
  scale?: number;
  min_scale?: number;
  max_scale?: number;
}
export interface AvatarData extends AvatarSnapshot {
  items: Avatar[];
}
export interface PersonaData {
  name: string;
  content: string;
  path?: string;
}
export interface Skill extends RecordData {
  skill_id: string;
  name: string;
  description: string;
  instructions: string;
  source?: string;
  enabled?: boolean;
  path?: string;
}
export interface RunRecord {
  id: string;
  manifest: RecordData;
  files: string[];
}
export interface RunData {
  session_id: string;
  items: RunRecord[];
}
export interface SystemPermissionsSnapshot {
  microphone: string;
  speech: string;
  screen: string;
  accessibility: boolean;
}
export interface LocalPermissionsState {
  supported: boolean;
  permissions?: SystemPermissionsSnapshot;
}
export interface TrayMenuLeafItem {
  id?: string;
  label?: string;
  type?: "normal" | "checkbox" | "radio" | "separator" | "hint" | "submenu";
  enabled?: boolean;
  checked?: boolean;
  active?: boolean;
  danger?: boolean;
  items?: TrayMenuLeafItem[];
}
export interface TrayMenuModel {
  title?: string;
  items?: TrayMenuLeafItem[];
}
export interface PanelBridge extends Bridge {
  openSetup?(): void;
  wechatRepair?(method: WeChatRepairMethod): Promise<WeChatRepairSnapshot>;
  onWeChatRepair?(callback: (snapshot: WeChatRepairSnapshot) => void): () => void;
  errors(): Promise<RecordData[]>;
  onState(callback: (state: RuntimeState) => void): () => void;
  onCamera(callback: (state: CameraSnapshot) => void): () => void;
  onEvent(
    callback: (event: {
      type: string; state?: RuntimeState; activation?: MemoryActivation; curation?: MemoryCurationRecord;
      admission?: MemoryAdmissionRecord;
    }) => void,
  ): () => void;
  onDesktop(
    callback: (
      state: AvatarSnapshot & { name?: string; bubble_open?: boolean },
    ) => void,
  ): () => void;
  onPet(callback: (state: PetFrame) => void): () => void;
  onPerform(callback: (name: string) => void): () => void;
  onInteract(
    callback: (value: { kind: string; velocity: number[] }) => void,
  ): () => void;
  onNewSession(callback: () => void): () => void;
  onPermissions?(callback: (state: LocalPermissionsState) => void): () => void;
  onNavigate?(callback: (view: string) => void): () => void;
  onTrayMenu?(callback: (model: TrayMenuModel) => void): () => void;
  desktopAction(action: string, params?: unknown): void;
  onDiagnostic(callback: (message: string) => void): () => void;
}
declare global {
  interface Window {
    boxagent: PanelBridge;
  }
}

export interface PetFrame {
  walkDirection?: -1 | 0 | 1;
  scene?: StageBackground;
  gameOverlay?: boolean;
  music?: boolean;
  action?: string;
  actionId?: string;
  url: string;
  viewport: { width: number; height: number };
  crop: { x: number; y: number; width: number; height: number };
  // 画布在整屏渲染层窗口内的位置。
  canvas: { x: number; y: number };
  overlayAnchors?: {
    face: { left: number; right: number; y: number };
    feet: { x: number; y: number };
  };
  caption?: { text: string; source?: string; sender?: string };
  footStatus?: { text: string; tone: "idle" | "playing" | "working" | "waiting" };
  state: string;
  pointer: number[];
}
import type { WeChatRepairMethod, WeChatRepairSnapshot } from './onboarding/types';
