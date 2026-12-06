import { ChevronDown, ShieldCheck } from 'lucide-react';
import { t } from '../i18n';
import { wechatMessages } from '../wechat-messages';
import type { WeChatRepairMethod, WeChatRepairSnapshot } from './types';

const checks = [
  { id: 'reading', name: '消息读取' },
  { id: 'listening', name: '监听预检' },
  { id: 'sending', name: '后台发送预检' },
] as const;

export function WeChatSetupFlow({ state, busy, action, inSettings = false }: {
  state: WeChatRepairSnapshot | null;
  busy: boolean;
  action: (method: WeChatRepairMethod) => void;
  inSettings?: boolean;
}) {
  const clientReady = state?.wechat?.client.state === 'ready';
  const configured = Boolean(state?.credentials.wechatConfigured);
  const enabled = Boolean(state?.credentials.wechatEnabled);
  const archiveReady = Boolean(state?.wechat?.downloadAvailable);
  return (
    <div className={inSettings ? 'wechat-repair-flow' : undefined}>
      <p className="setup-note">{t('副本隔离的是安装和本地数据。同账号登录副本可能让主微信下线。')}</p>
      <ol className="setup-wechat-steps">
        <li>
          <details className="setup-wechat-stage" open={!clientReady}>
            <summary>{t('准备微信副本')}<ChevronDown size={12} aria-hidden="true" /></summary>
            {state?.wechat?.client.code && <p>{t(wechatMessages[state.wechat.client.code] || wechatMessages.wechat_setup_failed)}</p>}
            <div className="setup-actions">
              {archiveReady && <button className="button" disabled={busy}
                onClick={() => action('wechat-provision')}>{t('准备微信副本')}</button>}
              <button className="button" disabled={busy} onClick={() => action('wechat-choose-existing')}>{t('使用已有微信副本')}</button>
              <button className="button" disabled={busy} onClick={() => action('wechat-choose-client')}>{t('选择微信安装包')}</button>
            </div>
            <p>{t('适配版本：4.1.15（build 270115）。原来的微信保持不变。')}</p>
          </details>
        </li>
        <li>
          <details className="setup-wechat-stage" open={Boolean(clientReady && (inSettings || !configured))}>
            <summary>{t('启动并扫码登录')}<ChevronDown size={12} aria-hidden="true" /></summary>
            <p>{t('已经登录微信副本时，可以使用当前登录的账号。需要重新授权时，先退出副本，再从这里启动并扫码。BoxAgent 会识别这次登录的账号。')}</p>
            {state?.credentials.wechatAccountSelected && <p role="status">
              {t(configured ? '已保存这个账号的读取授权。' : '已选定账号，请扫码以完成读取授权。')}
            </p>}
            <div className="setup-actions">
              <button className="button" disabled={busy || !clientReady}
                onClick={() => action('wechat-current-account')}>{t('使用当前登录账号')}</button>
              <button className="button primary" disabled={busy || !clientReady} onClick={() => action('wechat-capture')}>{t('启动并扫码登录')}</button>
            </div>
            <details className="setup-details">
              <summary>{t('手动指定账号（高级）')}<ChevronDown size={12} aria-hidden="true" /></summary>
              <p>{t('仅在自动识别失败时使用。选择微信副本数据里该账号的 db_storage 文件夹。')}</p>
              <div className="setup-actions">
                <button className="button" disabled={busy} onClick={() => action('wechat-choose-account')}>{t('选择账号数据文件夹')}</button>
                <button className="button" disabled={busy || !clientReady || !state?.credentials.wechatAccountSelected}
                  onClick={() => action('wechat-capture-selected')}>{t('按指定目录扫码')}</button>
              </div>
            </details>
            <details className="setup-details">
              <summary>{t('需要安装工具或重新授权？')}<ChevronDown size={12} aria-hidden="true" /></summary>
              <p>{t('首次登录检查和后台发送需要 Apple 命令行工具及系统调试授权。读取数据库还可能需要文件访问授权；辅助功能授权不能代替这些权限。')}</p>
              <button className="button" disabled={busy} onClick={() => action('wechat-developer-tools')}>{t('安装 Apple 命令行工具')}</button>
            </details>
          </details>
        </li>
        {!inSettings && <li>
          <details className="setup-wechat-stage" open={configured}>
            <summary>{t('检查并启用')}<ChevronDown size={12} aria-hidden="true" /></summary>
            <div className="setup-actions">
              <button className="button" disabled={busy || !configured} onClick={() => action('wechat-check')}>{t('检查读取与监听')}</button>
              <button className="button" disabled={busy || !configured} onClick={() => action('wechat-native')}>{t('后台发送预检')}</button>
              <button className="button" disabled={busy || (!configured && !enabled)}
                onClick={() => action(enabled ? 'wechat-disable' : 'wechat-enable')}>{t(enabled ? '停用微信' : '启用微信')}</button>
            </div>
            <p>{t('发送预检只定位文件传输助手和检查空草稿，不会写入或发送消息。副本主窗口需要保持打开。')}</p>
            {state?.wechat && <ul className="wechat-setup-status" aria-live="polite">
              {checks.map(({ id, name }) => {
                const result = state.wechat?.[id];
                return <li key={id}>
                  <strong>{t(name)}</strong>
                  <span className={result?.state === 'ready' ? 'is-ready' : undefined}>
                    {result?.state === 'ready' ? t('已通过') : t('待处理')}
                  </span>
                  {result?.code && <p>{t(wechatMessages[result.code] || wechatMessages.wechat_setup_failed)}</p>}
                </li>;
              })}
            </ul>}
          </details>
        </li>}
      </ol>
      {!inSettings && <p className="setup-security"><ShieldCheck size={15} aria-hidden="true" /><span>
        {t('读取凭据只加密保存在本机。启用提醒后，相关消息和会话上下文会交给你配置的模型处理；不会自动回复联系人。')}
      </span></p>}
    </div>
  );
}
