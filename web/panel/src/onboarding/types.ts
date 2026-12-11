export type Step = 'welcome' | 'providers' | 'components' | 'permissions' | 'wechat' | 'ready';
export interface Capability { state: 'checking' | 'ready' | 'missing' | 'invalid' | 'unavailable'; code: string }
export interface WeChatSetupChecks {
  client: Capability;
  reading: Capability;
  listening: Capability;
  sending: Capability;
  downloadAvailable: boolean;
}
export interface WeChatRepairSnapshot {
  applyPending?: boolean;
  busy: boolean;
  error: string;
  progress: { phase?: string; bytes?: number; total?: number | null } | null;
  credentials: { wechatEnabled?: boolean; wechatConfigured?: boolean; wechatAccountSelected?: boolean };
  wechat?: WeChatSetupChecks;
}
export type WeChatRepairMethod = 'snapshot' | 'cancel' | 'wechat-refresh' | 'wechat-apply'
  | 'wechat-provision' | 'wechat-download' | 'wechat-choose-client' | 'wechat-choose-existing'
  | 'wechat-choose-account' | 'wechat-current-account' | 'wechat-capture' | 'wechat-capture-selected'
  | 'wechat-check' | 'wechat-native'
  | 'wechat-enable' | 'wechat-disable' | 'wechat-developer-tools';
export interface StartupSnapshot {
  mode: 'checking' | 'needs_setup' | 'repair' | 'ready' | 'degraded';
  onboarding: { version: number; completed: boolean; step: Step; completedAt: string | null };
  credentials: { dashscope: boolean; deepseek: boolean; workspace: string; provider: 'deepseek' | 'codex'; embeddingKeepMultimodal?: boolean; wechatEnabled?: boolean; wechatConfigured?: boolean; wechatAccountSelected?: boolean };
  wechat?: WeChatSetupChecks;
  capabilities: Record<string, Capability>;
  permissions: { microphone: string; speech: string; screen: string; accessibility: boolean };
  permissionRepair?: boolean;
  decisionPreviewMigrated?: boolean;
  busy: boolean; error: string; canComplete: boolean; packaged: boolean;
  progress: { component: string; phase?: string; file?: string; bytes?: number; total?: number | null } | null;
}
export interface SetupBridge {
  request(method: string, params?: Record<string, string>): Promise<StartupSnapshot>;
  subscribe(callback: (snapshot: StartupSnapshot) => void): () => void;
}
declare global { interface Window { boxagentSetup: SetupBridge } }
