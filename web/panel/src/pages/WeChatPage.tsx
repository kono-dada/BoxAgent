import { Check, ChevronDown, ShieldCheck } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { locale } from '../preferences';
import type { PanelBridge } from '../types';
import { wechatMessages } from '../wechat-messages';
import { WeChatSetupFlow } from '../onboarding/WeChatSetupFlow';
import type { WeChatRepairMethod, WeChatRepairSnapshot } from '../onboarding/types';

type CheckKind = 'reading' | 'sending';
type ConnectionCheck = { state: 'ready' | 'missing' | 'unavailable'; code: string; checked_at?: number };
type Checks = Partial<Record<'reading' | 'listening' | 'sending', ConnectionCheck>>;
type ListenerState = 'disabled' | 'starting' | 'listening' | 'unavailable';
const listenerLabels = {
  disabled: '未启用',
  starting: '正在启动监听…',
  listening: '正在监听',
  unavailable: '监听需要处理',
  unknown: '暂时无法确认监听状态',
  checking: '正在检查监听状态…',
} as const;
const authChanges: ReadonlySet<WeChatRepairMethod> = new Set([
  'wechat-provision', 'wechat-download', 'wechat-choose-client', 'wechat-choose-existing',
  'wechat-choose-account', 'wechat-current-account', 'wechat-capture', 'wechat-capture-selected',
]);

const rows = [
  { id: 'reading', label: '消息读取', checking: 'reading' },
  { id: 'listening', label: '监听预检', checking: 'reading' },
  { id: 'sending', label: '后台发送预检', checking: 'sending' },
] as const;

export function WeChatPage({ bridge }: { bridge: PanelBridge }) {
  const [checks, setChecks] = useState<Checks>({});
  const [pending, setPending] = useState<CheckKind | null>(null);
  const [error, setError] = useState(false);
  const [repair, setRepair] = useState<WeChatRepairSnapshot | null>(null);
  const [repairPending, setRepairPending] = useState(false);
  const [repairError, setRepairError] = useState('');
  const [listener, setListener] = useState<ListenerState | 'unknown' | 'checking'>('checking');
  const checkRevision = useRef(0);
  const repairSection = useRef<HTMLDetailsElement>(null);
  const repairSummary = useRef<HTMLElement>(null);
  const repairing = repairPending || Boolean(repair?.busy);
  const supported = Boolean(bridge.wechatRepair) && repair?.error !== 'wechat_check_platform_unavailable';
  const configured = Boolean(repair?.credentials.wechatConfigured);
  const applyPending = Boolean(repair?.applyPending);
  const savedEnabled = Boolean(repair?.credentials.wechatEnabled);
  const enabled = savedEnabled || (!applyPending && listener === 'listening');
  const listening = !applyPending && listener === 'listening';
  const needsRepair = !applyPending && listener === 'unavailable';
  const readingReady = checks.reading?.state === 'ready' && checks.listening?.state === 'ready';

  useEffect(() => {
    let alive = true;
    const accept = (snapshot: WeChatRepairSnapshot) => {
      if (alive) setRepair(snapshot);
    };
    const unsubscribe = bridge.onWeChatRepair?.(accept);
    setRepairPending(Boolean(bridge.wechatRepair));
    void bridge.wechatRepair?.('wechat-refresh').then(accept).catch(() => {
      if (alive) setRepairError('wechat_setup_failed');
    }).finally(() => {
      if (alive) setRepairPending(false);
    });
    return () => {
      alive = false;
      unsubscribe?.();
    };
  }, [bridge]);

  useEffect(() => {
    if (!repair || repairing || !supported) return;
    let alive = true;
    const revision = checkRevision.current;
    void bridge.request<Checks>('wechat_check_history').then((result) => {
      if (alive && checkRevision.current === revision) setChecks(result);
    }).catch(() => {});
    return () => { alive = false; };
  }, [bridge, repair, repairing, supported]);

  useEffect(() => {
    if (repairing || !supported) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function checkListener() {
      try {
        const result = await bridge.request<{ state: ListenerState }>('wechat_listener_status');
        if (alive) setListener(result?.state && Object.hasOwn(listenerLabels, result.state)
          ? result.state : 'unknown');
      } catch {
        if (alive) setListener('unknown');
      }
      if (alive) timer = setTimeout(() => void checkListener(), 5000);
    }
    void checkListener();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [bridge, repairing, supported]);

  function openRepair() {
    if (!repairSection.current) return;
    repairSection.current.open = true;
    repairSummary.current?.focus();
    repairSection.current.scrollIntoView({ block: 'nearest' });
  }

  async function repairWeChat(method: WeChatRepairMethod) {
    if (!bridge.wechatRepair) return;
    if (method !== 'cancel') {
      setRepairPending(true);
      setRepairError('');
    }
    try {
      const snapshot = await bridge.wechatRepair(method);
      setRepair(snapshot);
      if (authChanges.has(method) && !snapshot.error) setChecks({});
      if (!snapshot.error && ['wechat-enable', 'wechat-disable', 'wechat-apply'].includes(method)) {
        setListener('checking');
      }
    } catch {
      setRepairError('wechat_setup_failed');
    } finally {
      if (method !== 'cancel') setRepairPending(false);
    }
  }

  async function check(kind: CheckKind) {
    checkRevision.current++;
    setPending(kind);
    setError(false);
    // A failed recheck must not leave a prior pass visible.
    setChecks((current) => kind === 'reading'
      ? { ...current, reading: undefined, listening: undefined }
      : { ...current, sending: undefined });
    const keys = kind === 'reading' ? ['reading', 'listening'] as const : ['sending'] as const;
    try {
      const result = await bridge.request<Checks>('wechat_check', { kind });
      const checked_at = Date.now();
      setChecks((current) => {
        const updated = { ...current };
        for (const key of keys) {
          const check = result[key];
          if (check) updated[key] = { ...check, checked_at };
        }
        return updated;
      });
    } catch {
      setError(true);
      const failed = { state: 'unavailable', code: '', checked_at: Date.now() } as const;
      setChecks((current) => ({ ...current, ...Object.fromEntries(keys.map(key => [key, failed])) }));
    } finally {
      setPending(null);
    }
  }

  const statusLabel = !supported ? '当前环境不支持微信连接'
    : repairing ? '正在处理微信配置…'
    : applyPending ? '配置待应用'
    : listener === 'disabled' && enabled ? '监听尚未启动'
    : listenerLabels[listener];
  const hint = !supported ? '微信连接检查需要在 macOS 上运行 BoxAgent。'
    : applyPending ? '应用配置后，BoxAgent 会按新设置重新启动后台服务。'
    : listening ? 'Coco 可以查询微信消息，后台也会监听来信。'
    : needsRepair ? '先运行读取与监听预检，必要时重新登录与授权。'
    : enabled && listener !== 'disabled' ? '监听就绪后，这里会显示「正在监听」。'
    : !configured ? '先登录微信副本并授权读取，再回到这里启用微信。'
    : readingReady ? '读取与监听预检已通过。打开上方开关即可开始监听。'
    : '启用时会先验证读取授权，通过后启动后台监听。';

  return (
    <>
      <section className="feature-card wechat-connection" aria-labelledby="wechat-connection-title">
        <header>
          <div className="wechat-connection-heading">
            <h2 id="wechat-connection-title">{t('微信消息监听')}</h2>
            <span id="wechat-connection-status"
              className={`wechat-listener-state ${listening && !repairing ? 'is-listening' : ''}`} role="status">
              <i aria-hidden="true" />{t(statusLabel)}
            </span>
          </div>
          {supported && <div className="wechat-check-actions">
            <button type="button" role="switch" className={`wechat-switch ${listening && !repairing ? 'is-listening' : ''}`}
              aria-checked={enabled} aria-labelledby="wechat-connection-title"
              aria-describedby="wechat-connection-status wechat-connection-hint"
              disabled={!repair || pending !== null || repairing || applyPending || (!configured && !enabled)}
              onClick={() => void repairWeChat(enabled ? 'wechat-disable' : 'wechat-enable')}>
              <span aria-hidden="true" />
            </button>
            {applyPending && <button type="button" className="button primary"
              disabled={repairing || pending !== null} onClick={() => void repairWeChat('wechat-apply')}>
              {t('应用微信配置')}
            </button>}
            {!applyPending && enabled && listener === 'disabled' && <button type="button" className="button"
              disabled={repairing || pending !== null} onClick={() => void repairWeChat('wechat-enable')}>
              {t('重试启用')}
            </button>}
            {(!configured || needsRepair) && <button type="button" className="button"
              disabled={!repair || repairing} onClick={openRepair}>
              {t(configured ? '查看授权设置' : '设置微信账号')}
            </button>}
          </div>}
        </header>
        <p id="wechat-connection-hint">{t(hint)}</p>
        {supported && <p id="wechat-connection-privacy" className="wechat-connection-privacy">
          <ShieldCheck size={16} aria-hidden="true" />
          {t('读取凭据只加密保存在本机。启用提醒后，相关消息和会话上下文会交给你配置的模型处理；不会自动回复联系人。')}
        </p>}
        {supported && (repairError || repair?.error) && (
          <p role="alert" className="feature-status">
            {t(wechatMessages[repairError || repair?.error || ''] || wechatMessages.wechat_setup_failed)}
          </p>
        )}
        {repairing && repair?.busy && <div className="wechat-check-actions">
          {repair.progress?.phase === 'login' && <p role="status">{t('请在微信窗口用手机扫码。')}</p>}
          <button className="button" onClick={() => void repairWeChat('cancel')}>{t('取消')}</button>
        </div>}
      </section>
      <section className="feature-card wechat-checks" aria-labelledby="wechat-check-title">
        <h2 id="wechat-check-title">{t('连接检查')}</h2>
        <div className="wechat-check-actions">
          <button className="button" disabled={pending !== null || repairing || !supported}
            onClick={() => void check('reading')}>
            {t('检查读取与监听')}
          </button>
          <button className="button" disabled={pending !== null || repairing || !supported}
            onClick={() => void check('sending')}>
            {t('运行发送预检')}
          </button>
        </div>
        <p>{t('发送预检只检查文件传输助手的会话和输入框。')}</p>
        <dl className="wechat-check-results" aria-live="polite">
          {rows.map((row) => {
            const result = checks[row.id];
            const checking = pending === row.checking;
            const passed = !checking && result?.state === 'ready';
            const word = checking ? '检查中…'
              : result?.state === 'ready' ? '已通过'
              : result ? '待处理' : '尚未检查';
            return (
              <div key={row.id}>
                <dt>{t(row.label)}</dt>
                <dd>
                  <div className="wechat-check-outcome">
                    <strong className={passed ? 'is-ready' : ''}>
                      {passed && <Check size={14} aria-hidden="true" />}{t(word)}
                    </strong>
                    {!checking && result?.checked_at && <time dateTime={new Date(result.checked_at).toISOString()}>
                      {t('上次检查 {0}', new Date(result.checked_at).toLocaleString(locale(), {
                        month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
                      }))}
                    </time>}
                  </div>
                  {!checking && result?.code && <p>{t(wechatMessages[result.code] || wechatMessages.wechat_setup_failed)}</p>}
                </dd>
              </div>
            );
          })}
        </dl>
        {error && <p role="alert" className="feature-status">{t('微信检查请求未完成，请确认后台已连接后重试。')}</p>}
      </section>
      {supported && <details className="feature-card wechat-checks wechat-repair" ref={repairSection}>
        <summary ref={repairSummary}>
          {t('重新登录与授权')}<ChevronDown size={16} aria-hidden="true" />
        </summary>
        <WeChatSetupFlow state={repair} busy={repairing || pending !== null}
          action={(method) => void repairWeChat(method)} inSettings />
      </details>}
    </>
  );
}
