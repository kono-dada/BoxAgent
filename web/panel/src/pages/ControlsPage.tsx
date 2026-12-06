import { t } from '../i18n';
import { useEffect, useState } from 'react';
import { Camera } from 'lucide-react';
import type { AvatarSnapshot, LocalPermissionsState, SystemPermissionsSnapshot } from '../types';
import { run, runtimeLabel, type PageProps } from '../hooks/useAction';

type PermissionKey = keyof SystemPermissionsSnapshot;

const PERMISSION_ROWS: { key: PermissionKey; label: string; description: string }[] = [
  { key: 'microphone', label: '麦克风', description: '用于语音对话与常驻语音唤醒' },
  { key: 'speech', label: '语音识别', description: '用于本机离线识别唤醒词' },
  { key: 'screen', label: '屏幕录制', description: '用于屏幕总结与游戏陪玩' },
  { key: 'accessibility', label: '辅助功能', description: '用于桌面任务操控' },
];

function isPermissionGranted(value: string | boolean): boolean {
  return value === true || value === 'granted';
}

function permissionStatusLabel(value: string | boolean): string {
  if (typeof value === 'boolean') return value ? t('已授权') : t('未授权');
  if (value === 'granted') return t('已授权');
  if (value === 'denied') return t('未授权');
  if (value === 'restricted') return t('系统限制');
  if (value === 'not-determined') return t('尚未申请');
  if (value === 'unavailable') return t('不可用');
  return t('未知');
}

export function Controls(props: PageProps<AvatarSnapshot & { unavailable?: string }>) {
  const { data, runtime, busy, act } = props;
  const [desktop, setDesktop] = useState<AvatarSnapshot>(data);
  const [permState, setPermState] = useState<LocalPermissionsState | null>(null);
  const [requestingPerm, setRequestingPerm] = useState<PermissionKey | 'refresh' | null>(null);
  useEffect(() => window.boxagent.onDesktop(setDesktop), []);
  useEffect(() => {
    let alive = true;
    const loadPermissions = () => {
      window.boxagent
        .request<LocalPermissionsState>('desktop_permissions')
        .then((next) => {
          if (alive) setPermState(next);
        })
        .catch(() => {});
    };
    loadPermissions();
    const stopPermissions = window.boxagent.onPermissions?.((next) => {
      if (alive) setPermState(next);
    });
    window.addEventListener('focus', loadPermissions);
    return () => {
      alive = false;
      stopPermissions?.();
      window.removeEventListener('focus', loadPermissions);
    };
  }, []);
  const displayDisabled = busy || Boolean(data.unavailable) || !desktop.appearance_ready || desktop.switching;
  const displayTarget = desktop.selected_display_id ?? 'together';
  const missingDisplay = displayTarget !== 'together' && !desktop.displays?.some(display => display.id === displayTarget);
  const perms = permState?.supported ? permState.permissions : undefined;
  return (
    <>
      {perms && (
        <section className="feature-card control-settings permissions-card">
          <div>
            <section>
              <h2>{t('系统权限（macOS）')}</h2>
              <p>{t('按需授权即可，不会阻断启动；录屏和辅助功能变更后可能需要退出重开。')}</p>
            </section>
            <button
              className="button"
              disabled={busy || requestingPerm !== null}
              onClick={() => {
                setRequestingPerm('refresh');
                void act<LocalPermissionsState>('desktop_permissions')
                  .then(setPermState)
                  .catch(() => {})
                  .finally(() => setRequestingPerm(null));
              }}
            >
              {t('刷新状态')}
            </button>
          </div>
          {PERMISSION_ROWS.map((row) => {
            const rawValue = perms[row.key];
            const granted = isPermissionGranted(rawValue);
            return (
              <div key={row.key}>
                <section>
                  <h2>{t(row.label)}</h2>
                  <p>{t(row.description)}</p>
                </section>
                <div className="permission-actions">
                  <span className={`permission-badge${granted ? ' is-granted' : ''}`}>
                    {permissionStatusLabel(rawValue)}
                  </span>
                  <button
                    className="button"
                    disabled={busy || requestingPerm !== null}
                    onClick={() => {
                      setRequestingPerm(row.key);
                      void act<LocalPermissionsState>('desktop_request_permission', { permission: row.key })
                        .then(setPermState)
                        .catch(() => {})
                        .finally(() => setRequestingPerm(null));
                    }}
                  >
                    {granted ? t('已授权') : t('前往授权')}
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}
      <section className="feature-card control-settings">
        <div>
          <section>
            <h2><label htmlFor="display-profile">{t('展示形态')}</label></h2>
            <p>{desktop.display_profile === 'hardware' && desktop.active_display_profile !== 'hardware'
              ? t('选择一块副屏后启用硬件展示。')
              : t('桌宠透出桌面。无触屏硬件在指定副屏铺满角色舞台。')}</p>
          </section>
          <select id="display-profile" className="pet-display-select" value={desktop.display_profile || 'desktop'}
            disabled={displayDisabled} onChange={(event) => run(act<AvatarSnapshot>('desktop_set_display_profile', {
              profile: event.target.value,
            }).then(setDesktop))}>
            <option value="desktop">{t('桌宠')}</option>
            <option value="hardware">{t('无触屏硬件')}</option>
          </select>
        </div>
        <div>
          <section><h2><label htmlFor="pet-display">{t('伙伴与聊天显示屏')}</label></h2><p>{t('伙伴、聊天与任务展示一起放在所选屏幕。')}</p></section>
          <select
            id="pet-display"
            className="pet-display-select"
            value={displayTarget}
            disabled={displayDisabled}
            onChange={(event) => run(act<AvatarSnapshot>('desktop_set_pet_display', {
              id: event.target.value === 'together' ? null : event.target.value,
            }).then(setDesktop))}
          >
            <option value="together">{t('随拖动切换屏幕')}</option>
            {missingDisplay && <option value={displayTarget} disabled>{t('所选屏幕已断开')}</option>}
            {desktop.displays?.map(display => (
              <option key={display.id} value={display.id}>
                {t(display.primary ? '主屏' : '副屏')} · {display.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <section><h2><label htmlFor="stage-background">{t('副屏背景')}</label></h2>
            <p>{t('在无触屏硬件形态下使用。')}</p>
          </section>
          <select id="stage-background" className="pet-display-select" value={desktop.stage_background || 'purple'}
            disabled={busy || Boolean(data.unavailable)} onChange={(event) => run(act<AvatarSnapshot>('desktop_set_stage_background', {
              background: event.target.value,
            }).then(setDesktop))}>
            <option value="purple">{t('雾紫')}</option>
            <option value="pink">{t('经典粉红')}</option>
          </select>
        </div>
        <div>
          <section><h2>{t('摄像头互动')}</h2></section>
          <button className="button" disabled={busy} onClick={() => run(act('desktop_open_camera'))}>
            <Camera size={16} aria-hidden="true" />{t('打开摄像头窗口')}
          </button>
        </div>
        <div>
          <section>
            <h2>{t('桌面对话小窗')}</h2>
            <p>{t('显示或收起原来的桌宠对话窗口。')}</p>
          </section>
          <button
            className="button"
            disabled={busy || Boolean(data.unavailable)}
            onClick={() => run(act('desktop_toggle_bubble'))}
          >
            {t('显示 / 收起')}
          </button>
        </div>
        <div>
          <section>
            <h2>{t('麦克风与语音')}</h2>
            <p>
              {t('当前')}
              {runtimeLabel(runtime.voice)}
              {t('· 快捷键 ⌃⌥空格')}
            </p>
          </section>
          <button className="button" disabled={busy} onClick={() => run(act('toggle_voice'))}>
            {runtime.voice === 'off' ? t('开启麦克风') : t('关闭麦克风')}
          </button>
        </div>
        <div>
          <section>
            <h2>{t('屏幕总结')}</h2>
            <p>
              {runtime.context_enabled ? t('已开启') : t('已关闭')} · {runtime.context_status || t('前台窗口摘要')}
            </p>
          </section>
          <button className="button" disabled={busy} onClick={() => run(act('toggle_context'))}>
            {runtime.context_enabled ? t('关闭屏幕总结') : t('开启屏幕总结')}
          </button>
        </div>
        <div>
          <section>
            <h2>{t('鸣潮陪玩')}</h2>
            <p>{t('开启陪玩时同时开启麦克风')}</p>
            {!runtime.game_companion_available && <p>{t('当前运行环境尚未启用陪玩功能')}</p>}
          </section>
          <button className="button" role="switch" aria-label={t('鸣潮陪玩')}
            aria-checked={Boolean(runtime.game_companion_enabled)}
            disabled={busy || !runtime.game_companion_available}
            onClick={() => run(act('set_companion_session', { game: 'wuwa', enabled: !runtime.game_companion_enabled }))}>
            {runtime.game_companion_enabled ? t('退出鸣潮陪玩') : t('开启鸣潮陪玩')}
          </button>
        </div>
        {runtime.context_text && <p className="context-summary">{runtime.context_text}</p>}
        <div>
          <section>
            <h2>{t('LOL 游戏陪玩')}</h2>
            <p>{runtime.lol_companion_text || t('开启后进入对局，保持语音连接即可听到陪伴提醒。')}</p>
            <p>{t('读取本机公开对局数据；已开启的屏幕总结会作为补充。')}</p>
          </section>
          <button className="button" role="switch" aria-label={t('LOL 游戏陪玩')}
            aria-checked={Boolean(runtime.lol_companion_enabled)} disabled={busy}
            onClick={() => run(act('set_companion_session', { game: 'lol', enabled: !runtime.lol_companion_enabled }))}>
            {runtime.lol_companion_enabled ? t('关闭 LOL 陪玩') : t('开启 LOL 陪玩')}
          </button>
        </div>
        <div>
          <section>
            <h2>{t('诊断日志目录')}</h2>
            <p>{t('打开原来的本机日志与诊断文件。')}</p>
          </section>
          <button
            className="button"
            disabled={busy || Boolean(data.unavailable)}
            onClick={() => run(act('desktop_open_logs'))}
          >
            {t('打开目录')}
          </button>
        </div>
        {data.unavailable && <p className="feature-status">{t('桌宠未连接，请先启动桌宠。Engine 控制仍可使用。')}</p>}
      </section>
      <section className="feature-card control-settings">
        <div>
          <section>
            <h2>{t('退出伙伴')}</h2>
            <p>{t('结束桌宠与后台 Engine。')}</p>
          </section>
          <button
            className="button danger"
            disabled={busy || Boolean(data.unavailable)}
            onClick={() => {
              if (confirm(t('退出 BoxAgent 桌宠和后台 Engine？'))) run(act('desktop_quit'));
            }}
          >
            {t('退出 BoxAgent')}
          </button>
        </div>
      </section>
    </>
  );
}
