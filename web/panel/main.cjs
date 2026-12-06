const { app, BrowserWindow, ipcMain, Menu, protocol, safeStorage, systemPreferences, shell, dialog, desktopCapturer } = require("electron");
const { CameraWindow } = require("./camera/window.cjs");
protocol.registerSchemesAsPrivileged([{ scheme: 'boxagent-camera', privileges: {
  standard: true, secure: true, supportFetchAPI: true, corsEnabled: true,
} }]);
const fs = require("node:fs");
const path = require("node:path");
const { EngineClient } = require("./engine-client.cjs");
const { ServiceClient } = require("./desktop/service-client.cjs");
const { DesktopHost } = require("./desktop/host.cjs");
const { publicSourceUrl } = require('./desktop/web-links.cjs');
const { resolvePaths } = require('./startup/paths.cjs');
const { createPageLoader, resolveDevOrigin } = require('./startup/renderer.cjs');
const packaged = app.isPackaged && !process.defaultApp;
const devOrigin = resolveDevOrigin({ packaged });
const loadPage = createPageLoader(__dirname, devOrigin);
const paths = resolvePaths({ packaged, panel: __dirname, appData: app.getPath('appData') });
const root = paths.root;
app.setName("BoxAgent");
const productIcon = path.join(__dirname, "public/brand/boxagent-icon.png");
const data = paths.data;
const setupEnabled = packaged || process.argv.includes('--setup');
let companionMode = packaged || process.argv.includes("--desktop");
const smoke = process.argv.includes("--smoke");
const methods = new Set([
  "state",
  "list_sessions",
  "context_snapshot",
  "context_entry",
  "session_timeline",
  "session_events",
  "memory_snapshot",
  "wechat_check",
  "wechat_listener_status",
  "memory_activation",
  "memory_evidence",
  "delete_memory_node",
  "create_session",
  "activate_session",
  "archive_session",
  "toggle_voice",
  "toggle_context",
  "set_game_companion_mode",
  "toggle_lol_companion",
  "set_companion_session",
  "set_companion_audio",
  "submit_text",
  "cancel_task",
  "cancel_all_tasks",
  "answer_approval",
  "list_skills",
  "create_skill",
  "update_skill",
  "set_skill_enabled",
  "delete_skill",
]);
const desktopMethods = new Set([
  "desktop_snapshot",
  "desktop_set_pet_scale",
  "desktop_set_pet_display",
  "desktop_set_display_profile",
  "desktop_set_stage_background",
  "desktop_toggle_bubble",
  "desktop_avatars",
  "desktop_preview_avatar",
  "desktop_select_avatar",
  "desktop_persona",
  "desktop_save_persona",
  "desktop_runs",
  "desktop_open_run",
  "desktop_open_logs",
  "desktop_open_game_news",
  "desktop_quit",
]);
let client,
  camera,
  service,
  host,
  panel,
  disposed = false,
  reconnect,
  shuttingDown = false;
let startup, setupWindow, localPermissions, devWeChat, serviceEnvironment = process.env;
const windows = new Set();
const broadcast = (channel, value) => {
  for (const window of windows)
    if (!window.isDestroyed()) window.webContents.send(channel, value);
};
function registerWindow(window) {
  windows.add(window);
  window.on("closed", () => windows.delete(window));
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.webContents.on("will-navigate", (event) => event.preventDefault());
  window.webContents.on("will-redirect", (event) => event.preventDefault());
}
function navigatePanel(view) {
  if (typeof view !== "string" || !view || !panel || panel.isDestroyed()) return;
  if (panel.webContents.isLoading()) {
    panel.webContents.once("did-finish-load", () => {
      if (panel && !panel.isDestroyed()) panel.webContents.send("panel:navigate", view);
    });
  } else {
    panel.webContents.send("panel:navigate", view);
  }
}
function showPanel(initialView) {
  if (panel && !panel.isDestroyed()) {
    panel.show();
    panel.focus();
    navigatePanel(initialView);
    return panel;
  }
  panel = new BrowserWindow({
    width: 1200,
    height: 820,
    show: false,
    minWidth: 740,
    minHeight: 560,
    title: "BoxAgent · 伙伴控制台",
    icon: productIcon,
    titleBarStyle: "hiddenInset",
    trafficLightPosition: { x: 16, y: 15 },
    backgroundColor: "#ffffff",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      additionalArguments: setupEnabled ? ['--boxagent-setup'] : [],
    },
  });
  registerWindow(panel);
  // A foreground console must sit above both the pet renderer and its mouse window.
  if (process.platform === 'darwin') {
    const consoleWindow = panel;
    consoleWindow.on('focus', () => consoleWindow.setAlwaysOnTop(true, 'floating', 3));
    consoleWindow.on('blur', () => consoleWindow.setAlwaysOnTop(false));
  }
  panel.on("closed", () => {
    panel = null;
  });
  void loadPage(panel, "index");
  navigatePanel(initialView);
  panel.show();
  return panel;
}
let startingDesktop;
function startService() {
  if (service && service.child.exitCode === null && service.child.signalCode === null) return;
  service = undefined;
  fs.mkdirSync(path.join(data, 'logs'), { recursive: true });
  const log = fs.openSync(path.join(data, 'logs/desktop-service.log'), 'a');
  try {
    const args = setupEnabled ? ['--task-provider', serviceEnvironment.BOXAGENT_TASK_PROVIDER || 'deepseek'] :
      JSON.parse(process.env.BOXAGENT_DESKTOP_ARGS || '[]');
    service = new ServiceClient({
      root, data, log, args, pythonSource: paths.pythonSource,
      python: setupEnabled ? paths.python : undefined, environment: serviceEnvironment,
    });
  } finally { fs.closeSync(log); }
  service.on('diagnostic', message => { broadcast('engine:diagnostic', message); host?.feedback(message); });
}
async function stopService() {
  host?.close(); host = undefined; startingDesktop = undefined;
  const previous = service; service = undefined;
  await previous?.close();
}
function startDesktop() {
  if (startingDesktop) return startingDesktop;
  companionMode = true;
  startingDesktop = (async () => {
    if (devWeChat) serviceEnvironment = await devWeChat.environment(process.env);
    startService();
    host = new DesktopHost({
      app,
      service,
      client,
      data,
      showPanel: (view) => showPanel(typeof view === "string" ? view : undefined),
      showCamera: () => camera.show(),
      broadcast,
      registerWindow,
      loadPage,
      wakeAllowed: () => {
        if (!setupEnabled && !localPermissions) return true;
        const permissions = setupEnabled ? startup?.permissions.snapshot() : localPermissions?.snapshot();
        const signature = JSON.stringify(permissions);
        if (host && host.lastWakePermissions !== signature) {
          host.lastWakePermissions = signature;
          try {
            fs.appendFileSync(path.join(data, 'logs/wake-permissions.jsonl'),
              JSON.stringify({ at: new Date().toISOString(), permissions }) + '\n', { mode: 0o600 });
          } catch { /* Diagnostics must not prevent voice startup. */ }
        }
        return permissions?.speech === 'granted' && permissions.microphone === 'granted';
      },
    });
    await host.start();
    await app.dock?.show();
  })().catch(error => { startingDesktop = undefined; throw error; });
  return startingDesktop;
}

function wechatRepairSnapshot(snapshot) {
  const { busy, error, progress, credentials, wechat, applyPending } = snapshot;
  return {
    busy, wechat, applyPending: Boolean(applyPending),
    error: !error || /^(wechat_[a-z_]+|setup_busy|cancelled|credential_store_locked|configuration_unreadable)$/.test(error)
      ? error : 'wechat_setup_failed',
    progress: progress?.component === 'wechat'
      ? { phase: progress.phase, bytes: progress.bytes, total: progress.total } : null,
    credentials: { wechatEnabled: Boolean(credentials.wechatEnabled),
      wechatAccountSelected: Boolean(credentials.wechatAccountSelected),
      wechatConfigured: Boolean(credentials.wechatConfigured) },
  };
}
function broadcastWeChat(snapshot) {
  if (panel && !panel.isDestroyed()) panel.webContents.send('wechat:repair-state', wechatRepairSnapshot(snapshot));
}
async function pauseWeChatEngine() {
  if (!service) return;
  const state = await client.request('state');
  if (['accepted', 'running', 'awaiting_approval', 'cancelling'].includes(state.task)
      || state.voice !== 'off' || state.speaking || (state.camera_status && state.camera_status !== 'off')) {
    throw Error('wechat_repair_engine_busy');
  }
  await stopService();
}
async function applyDevWeChat() {
  const next = await devWeChat.environment(process.env);
  if (service) {
    const names = new Set([...Object.keys(serviceEnvironment), ...Object.keys(next)]);
    const changed = [...names].some(name =>
      name.startsWith('BOXAGENT_WECHAT_') && serviceEnvironment[name] !== next[name]);
    if (!changed) return;
    await pauseWeChatEngine();
  }
  if (!shuttingDown) await startDesktop();
}
// Lock identity includes data directory so isolated fixtures cannot steal the live app.
app.setPath(
  "userData",
  process.env.BOXAGENT_ELECTRON_USER_DATA ||
    path.join(data, "runtimes/electron"),
);
if (
  !smoke &&
  !app.requestSingleInstanceLock({
    mode: companionMode ? "desktop" : "panel",
    python: process.env.BOXAGENT_DESKTOP_PYTHON,
    args: process.env.BOXAGENT_DESKTOP_ARGS,
  })
)
  app.quit();
app.on("second-instance", (_event, _argv, _cwd, info) => {
  if (info?.mode === "desktop") {
    if (host) host.showBubble();
    else if (info.python) {
      process.env.BOXAGENT_DESKTOP_PYTHON = info.python;
      process.env.BOXAGENT_DESKTOP_ARGS = info.args || "[]";
      void startDesktop().catch((error) => {
        console.error(error);
        showPanel();
      });
    } else showPanel();
  } else showPanel();
});
app.whenReady().then(async () => {
  if (!smoke && !app.hasSingleInstanceLock()) return;
  app.dock?.setIcon(productIcon);
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      {
        label: "BoxAgent",
        submenu: [
          { label: "关于 BoxAgent", role: "about" },
          { label: '设置与权限…', accelerator: 'CmdOrCtrl+,', click: () => {
            if (localPermissions) { showPanel('controls'); return; }
            if (!startup || !setupWindow) return;
            void startup.request('repair-permissions').then(() => setupWindow.show());
          } },
          { type: "separator" },
          { role: "hide" },
          { role: "hideOthers" },
          { role: "unhide" },
          { type: "separator" },
          { label: "退出 BoxAgent", role: "quit" },
        ],
      },
      {
        label: "编辑",
        submenu: [
          { role: "undo" },
          { role: "redo" },
          { type: "separator" },
          { role: "cut" },
          { role: "copy" },
          { role: "paste" },
          { role: "selectAll" },
        ],
      },
    ]),
  );
  client = new EngineClient(path.join(data, "engine.sock"));
  camera = new CameraWindow({ root, panelRoot: __dirname, client, registerWindow, devOrigin,
    onState: (state) => broadcast('desktop:camera', state) });
  ipcMain.handle('camera:request', (event, method, params) => camera.request(event, method, params));
  client.on("state", (state, event) => {
    if (event?.state) {
      broadcast("engine:state", state);
      host?.stateChanged(state, event);
    }
    broadcast("engine:event", event);
  });
  client.on("online", () => {
    host?.updateMenu();
    broadcast("engine:diagnostic", "Engine 已连接");
  });
  client.on("diagnostic", (message) => broadcast("engine:diagnostic", message));
  client.on("offline", () => {
    host?.syncWakeWord();
    host?.updateMenu();
    camera.disconnected();
    broadcast("engine:diagnostic", "Engine 已断开");
    if (!disposed) reconnect = setTimeout(() => client.connect(), 1000);
  });
  ipcMain.handle("engine:request", async (event, method, params) => {
    if (!windows.has(BrowserWindow.fromWebContents(event.sender)))
      throw Error("未知窗口");
    if (method === 'desktop_permissions') {
      if (!localPermissions) return { supported: false };
      return { supported: true, permissions: await localPermissions.refresh() };
    }
    if (method === 'desktop_request_permission') {
      if (!localPermissions) throw Error('当前运行模式不支持本机权限管理');
      const permission = params?.permission;
      if (!['microphone', 'speech', 'screen', 'accessibility'].includes(permission))
        throw Error('无效的权限类型');
      return { supported: true, permissions: await localPermissions.request(permission) };
    }
    if (method === 'desktop_open_web_source') {
      const url = publicSourceUrl(params?.url);
      return shell.openExternal(url).then(() => ({ status: 'opened' }));
    }
    if (method === 'desktop_open_camera') { camera.show(); return { status: 'opened' }; }
    if (method === 'desktop_toggle_camera') return camera.toggle();
    if (method === 'desktop_camera_state') return camera.snapshot();
    if (desktopMethods.has(method))
      return host
        ? host.request(method, params)
        : Promise.reject(Error("请启动完整桌宠以使用此功能"));
    if (method === 'wechat_check_history' || method === 'wechat_check') {
      if (event.sender !== panel?.webContents) throw Error('untrusted_setup_request');
      const controller = startup || devWeChat;
      if (method === 'wechat_check_history') return controller?.wechat.latestPreflights() ?? {};
      if (controller) {
        const stillApplied = () => !controller.snapshot().busy && !controller.snapshot().applyPending;
        return controller.wechat.trackPreflight(params?.kind, () => client.request(method, params),
          { stillApplied });
      }
    }
    if (!methods.has(method)) throw Error("面板未提供此操作");
    return client.request(method, params);
  });
  ipcMain.handle("engine:errors", async () => {
    try {
      const file = await fs.promises.open(
        path.join(data, "logs/errors.jsonl"),
        "r",
      );
      try {
        const size = (await file.stat()).size,
          buffer = Buffer.alloc(Math.min(size, 128000));
        await file.read(
          buffer,
          0,
          buffer.length,
          Math.max(0, size - buffer.length),
        );
        return buffer
          .toString()
          .split("\n")
          .flatMap((line) => {
            try {
              return [JSON.parse(line)];
            } catch {
              return [];
            }
          })
          .slice(-100);
      } finally {
        await file.close();
      }
    } catch (error) {
      if (error.code === "ENOENT") return [];
      throw error;
    }
  });
  if (!setupEnabled && process.platform === 'darwin') {
    const { Permissions } = require('./startup/permissions.cjs');
    const { SpeechPermissions } = require('./startup/speech.cjs');
    const { LocalPermissions } = require('./desktop/local-permissions.cjs');
    localPermissions = new LocalPermissions({ dialog,
      permissions: new Permissions(systemPreferences, shell, {
        speech: new SpeechPermissions(),
        onVoiceGranted: () => host?.syncWakeWord(),
        requestScreen: () => desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: 0, height: 0 }, fetchWindowIcons: false }),
      }),
      record: permissions => {
        fs.mkdirSync(path.join(data, 'logs'), { recursive: true });
        fs.writeFileSync(path.join(data, 'logs/local-permissions.json'), JSON.stringify({
          at: new Date().toISOString(), executable: process.execPath, permissions,
        }, null, 2), { mode: 0o600 });
      },
      onChange: permissions => broadcast('desktop:permissions', { supported: true, permissions }),
    });
    await localPermissions.refresh();
    app.on('browser-window-focus', () => { void localPermissions.refresh().catch(console.error); });
  }
  if (!setupEnabled && process.platform === 'darwin' && companionMode) {
    const { CredentialStore } = require('./startup/credentials.cjs');
    const { DevWeChatRepair } = require('./startup/dev-wechat.cjs');
    devWeChat = new DevWeChatRepair({
      paths, credentials: new CredentialStore(path.join(data, 'state/wechat-dev-credentials.json'), safeStorage),
      broadcast: broadcastWeChat, apply: applyDevWeChat, pause: pauseWeChatEngine,
    });
  }
  if (setupEnabled) {
    const { StartupCoordinator } = require('./startup/coordinator.cjs');
    const { CredentialStore } = require('./startup/credentials.cjs');
    const { Permissions } = require('./startup/permissions.cjs');
    const { SpeechPermissions } = require('./startup/speech.cjs');
    startup = new StartupCoordinator({ paths,
      permissionReviewIdentity: require('./startup/permission-identity.cjs').permissionIdentity(process.execPath, app.getVersion()),
      credentials: new CredentialStore(path.join(data, 'state/credentials.json'), safeStorage),
      permissions: new Permissions(systemPreferences, shell, {
        speech: new SpeechPermissions(),
        onVoiceGranted: () => host?.syncWakeWord(),
        requestScreen: async () => {
        await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: 0, height: 0 }, fetchWindowIcons: false });
      } }),
      ensureEngine: async environment => {
        serviceEnvironment = environment; startService(); client.connect();
        const deadline = Date.now() + 30000;
        while (Date.now() < deadline) {
          try { const health = await client.request('health'); if (health?.status === 'ready') return; }
          catch { /* Bounded, read-only retries while the socket is being created. */ }
          await new Promise(resolve => setTimeout(resolve, 250));
        }
        throw Error('engine_start_failed');
      }, stopEngine: stopService, enterDesktop: startDesktop,
      broadcast: snapshot => {
        setupWindow?.send(snapshot);
        broadcastWeChat(snapshot);
      },
    });
    setupWindow = require('./startup/window.cjs').createSetupWindow({ app, BrowserWindow, ipcMain, panelRoot: __dirname, registerWindow, loadPage, coordinator: startup, shell, dialog });
    ipcMain.on('setup:open', event => {
      if (event.sender !== panel?.webContents) return;
      if (!startup.busy) void startup.request('repair');
      setupWindow.show();
    });
  }
  ipcMain.handle('wechat:repair', async (event, method) => {
    if (!panel || panel.isDestroyed() || event.sender !== panel.webContents || typeof method !== 'string')
      throw Error('untrusted_setup_request');
    const controller = startup || devWeChat;
    if (!controller || process.platform !== 'darwin')
      return wechatRepairSnapshot({ error: 'wechat_check_platform_unavailable', credentials: {} });
    if (method === 'snapshot' || method === 'cancel') return wechatRepairSnapshot(await controller.request(method));
    const { wechatAction } = require('./startup/wechat-actions.cjs');
    try {
      const command = await wechatAction({ method, app, dialog, window: panel, busy: controller.snapshot().busy });
      if (command && startup && command.method !== 'wechat-apply')
        return wechatRepairSnapshot(await startup.request(command.method, command.params, { pauseEngine: pauseWeChatEngine }));
      if (command && devWeChat) return wechatRepairSnapshot(await devWeChat.request(command.method, command.params));
      return wechatRepairSnapshot(controller.snapshot());
    } catch (error) {
      return wechatRepairSnapshot({ ...controller.snapshot(), error: error.message });
    }
  });
  ipcMain.on("desktop:action", (event, action, params) => {
    if (!host || !windows.has(BrowserWindow.fromWebContents(event.sender)))
      return;
    if (action === "show-panel") showPanel();
    else if (action === 'display-menu') host.showDisplayMenu(event.sender);
    else if (action === "show-tasks") host.showTasks();
    else if (action === "collapse-tasks") host.collapseTasks();
    else if (action === "pin-tasks") host.pinTasks();
    else if (action === "hide-bubble") host.hideBubble();
    else if (action === "chat-hold") host.holdChat(event.sender, params);
    else if (action === "game-dock-toggle") host.toggleGameDock(event.sender);
    else if (action === "dismiss-feedback") host.dismissFeedback();
    else if (action === "resize-bubble")
      host.resizeBubble(event.sender, params);
    else if (action === "drag") host.dragWindow(event.sender, params);
    else if (action === "pet-pointer") host.petPointer(event.sender);
    else if (action === "pet-perform")
      host.performPet(event.sender, params?.name ?? params);
    else if (action === "pet-ready") {
      host.rendererReady(event.sender);
    } else if (action === "pet-report")
      void host
        .report(event.sender, params)
        .catch((error) => host.feedback(error.message));
    else if (action === "tray-menu-action") host.executeTrayAction(params?.id);
    else if (action === "tray-menu-close") host.hideTrayMenu();
    else if (action === "tray-menu-resize") host.resizeTrayMenu(event.sender, params?.height);
    else if (action === "tray-menu-ready") host.sendTrayMenu();
    else if (action === "context-menu")
      host.menu?.popup({ window: BrowserWindow.fromWebContents(event.sender) });
  });
  client.connect();
  if (setupEnabled) {
    setupWindow.show();
    void startup.start().then(snapshot => {
      if (snapshot.onboarding.completed && ['ready', 'degraded'].includes(snapshot.mode) &&
          snapshot.capabilities.engine?.state === 'ready' && !snapshot.error) setupWindow.hide();
    });
  } else if (companionMode) {
    try {
      await startDesktop();
    } catch (error) {
      console.error(error);
      host?.feedback(error.message);
      showPanel();
    }
  } else showPanel();
  if (smoke)
    panel.webContents.once("did-finish-load", async () => {
      try {
        await require("./tests/smoke.cjs").runSmoke(panel);
        app.quit();
      } catch (error) {
        console.error(error);
        app.exit(1);
      }
    });
}).catch(error => {
  console.error(error);
  try {
    fs.mkdirSync(path.join(data, 'logs'), { recursive: true });
    fs.appendFileSync(path.join(data, 'logs/desktop-startup-errors.log'),
      `${new Date().toISOString()} ${error.stack || error.message}\n`, { mode: 0o600 });
  } catch { /* Show startup errors even when the log directory is unavailable. */ }
  void dialog.showMessageBox({ type: 'error', message: 'BoxAgent 启动未完成',
    detail: `${error.message}\n请查看数据目录中的 logs/desktop-startup-errors.log。` });
});
app.on("window-all-closed", () => {
  if (!companionMode) app.quit();
});
app.on("before-quit", (event) => {
  if (shuttingDown) return;
  event.preventDefault();
  shuttingDown = true;
  disposed = true;
  startup?.close();
  devWeChat?.close();
  localPermissions?.close();
  clearTimeout(reconnect);
  host?.close();
  void camera?.stop();
  client?.removeAllListeners();
  client?.close();
  Promise.resolve(service?.close())
    .catch((error) => console.error(error))
    .finally(() => app.quit());
});
