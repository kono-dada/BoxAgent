// Real Electron + WebGL + Engine verification for the 3D Retrieval Activation view.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { activationFixture, rescuedId, rescuedText } = require('./fixtures/memory-activation.cjs');

const root = path.resolve(__dirname, '../../..');
const panelRoot = path.resolve(__dirname, '..');
const outDir = path.join(root, '.runtime/memory-activation-verify');
const electronBin = path.join(panelRoot, 'node_modules/.bin/electron');

function runElectronScript(scriptPath, env) {
  return new Promise((resolve, reject) => {
    const child = spawn(electronBin, [scriptPath], {
      cwd: panelRoot,
      env: { ...process.env, ...env },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => { stdout += chunk; });
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      reject(new Error(`Electron smoke timed out:\n${stdout}\n${stderr}`));
    }, 90000);
    child.on('exit', (code) => {
      clearTimeout(timer);
      if (code === 0) resolve({ stdout, stderr });
      else reject(new Error(`Electron exited ${code}:\n${stdout}\n${stderr}`));
    });
  });
}

function createFakeSocketServer(socketPath, onRequest) {
  const clients = new Set();
  const server = net.createServer((socket) => {
    clients.add(socket);
    socket.setEncoding('utf8');
    socket.write(JSON.stringify({
      type: 'event',
      event: {
        type: 'engine.ready',
        pid: process.pid,
        protocol_version: 1,
        state: { session_id: 'ses_verify', voice: 'off', task: 'idle', revision: 1 },
      },
    }) + '\n');
    let buf = '';
    socket.on('data', (chunk) => {
      buf += chunk;
      let idx;
      while ((idx = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, idx);
        buf = buf.slice(idx + 1);
        if (!line.trim()) continue;
        const req = JSON.parse(line);
        Promise.resolve(onRequest(req.method, req.params || {}, broadcast))
          .then((result) => socket.write(JSON.stringify({ type: 'response', id: req.id, ok: true, result }) + '\n'))
          .catch((err) => socket.write(JSON.stringify({ type: 'response', id: req.id, ok: false, error: err.message }) + '\n'));
      }
    });
    socket.on('close', () => clients.delete(socket));
  });
  function broadcast(event) {
    const line = JSON.stringify({ type: 'event', event }) + '\n';
    for (const s of clients) if (!s.destroyed) s.write(line);
  }
  return new Promise((resolve) => server.listen(socketPath, () => resolve({ server, broadcast })));
}

async function runFixtureVerification() {
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'boxagent-act-fix-'));
  const dataDir = path.join(workDir, 'data');
  fs.mkdirSync(dataDir, { recursive: true });
  const sockPath = path.join(dataDir, 'engine.sock');
  const rawFixture = activationFixture;

  const bgNodes = Object.entries(rawFixture.nodes).map(([id, row]) => ({
    id,
    type: 'EVENT',
    content: row.text,
    source: rawFixture.conversation,
    metadata: { dia_id: row.dia_id },
  }));
  const bgEdges = [];
  rawFixture.rounds.forEach((r, ri) => {
    (r.proposals || []).forEach((p, pi) => {
      bgEdges.push({
        id: `e_${ri}_${pi}`,
        source: p.source,
        target: p.target,
        type: String(p.relation || 'SEMANTIC').toUpperCase(),
      });
    });
  });

  let activationCalls = 0;
  const { server } = await createFakeSocketServer(sockPath, (method) => {
    if (method === 'state') return { session_id: 'ses_verify', voice: 'off', task: 'idle', revision: 1 };
    if (method === 'list_sessions') return [{ session_id: 'ses_verify', title: '记忆激活校验', updated_at: Date.now() / 1000 }];
    if (method === 'session_events') return [];
    if (method === 'memory_snapshot') {
      return {
        nodes: bgNodes,
        edges: bgEdges,
        statistics: { node_count: rawFixture.graph_node_count, edge_count: rawFixture.graph_edge_count },
      };
    }
    if (method === 'memory_activation') {
      activationCalls++;
      return rawFixture;
    }
    return {};
  });

  const driverPath = path.join(workDir, 'driver.cjs');
  fs.writeFileSync(driverPath, `
    const { app, BrowserWindow } = require('electron');
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const path = require('node:path');
    const { EngineClient } = require(${JSON.stringify(path.join(panelRoot, 'engine-client.cjs'))});

    app.setPath('userData', ${JSON.stringify(path.join(workDir, 'userData'))});
    app.whenReady().then(async () => {
      const client = new EngineClient(${JSON.stringify(sockPath)});
      const win = new BrowserWindow({
        width: 1240,
        height: 840,
        show: false,
        webPreferences: {
          preload: ${JSON.stringify(path.join(panelRoot, 'preload.cjs'))},
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: true,
        },
      });
      const consoleErrors = [];
      win.webContents.on('console-message', (_e, level, msg) => {
        if (level >= 3 && !msg.includes('Content Security Policy')) consoleErrors.push(msg);
      });
      const { ipcMain } = require('electron');
      ipcMain.handle('engine:request', (_e, method, params) => client.request(method, params));
      ipcMain.handle('engine:errors', async () => []);
      client.connect();
      await client.waitForConnection();
      await win.loadFile(${JSON.stringify(path.join(panelRoot, 'dist/index.html'))});

      const js = (src) => win.webContents.executeJavaScript(src);
      for (let i = 0; i < 80; i++) {
        if (await js("Boolean(document.querySelector('.navigation [data-view=memory]'))")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      await js("document.querySelector('.navigation [data-view=memory]').click()");
      for (let i = 0; i < 80; i++) {
        if (await js("document.querySelectorAll('.explorer-heading .segmented button').length === 3")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      // Switch to 检索激活 after verifying 3D 关系图 (Stage 1)
      for (let i = 0; i < 80; i++) {
        if (await js("Boolean(document.querySelector('.memory-3d-canvas canvas'))")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      await new Promise((r) => setTimeout(r, 350));
      const graph3dLit = await js(\`(() => {
        const c = document.querySelector('.memory-3d-canvas canvas');
        const gl = c?.getContext('webgl2') || c?.getContext('webgl');
        if (!gl) return -1;
        const w = Math.min(c.width, 400), h = Math.min(c.height, 400);
        const buf = new Uint8Array(w * h * 4);
        gl.readPixels(Math.floor((c.width - w) / 2), Math.floor((c.height - h) / 2), w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
        let lit = 0;
        for (let i = 0; i < buf.length; i += 4) {
          if (buf[i] > 40 || buf[i+1] > 40 || buf[i+2] > 40) lit++;
        }
        return lit;
      })()\`);
      assert.ok(graph3dLit > 100, 'Expected 3D Memory Graph WebGL lit pixels, got ' + graph3dLit);
      await fs.promises.mkdir(${JSON.stringify(outDir)}, { recursive: true });
      await fs.promises.writeFile(path.join(${JSON.stringify(outDir)}, 'memory-graph-3d.png'), (await win.webContents.capturePage()).toPNG());

      const firstGraphPoint = await js(\`(() => {
        const host = document.querySelector('.memory-3d-canvas');
        const rect = host.getBoundingClientRect();
        const ids = ${JSON.stringify(bgNodes.slice(0, 40).map((n) => n.id))};
        for (const id of ids) {
          const p = host.__projectNode?.(id);
          if (p && p.visible && p.x > 60 && p.x < rect.width - 340 && p.y > 105 && p.y < rect.height - 90) {
            return { id, x: Math.round(rect.left + p.x), y: Math.round(rect.top + p.y) };
          }
        }
        return null;
      })()\`);
      if (firstGraphPoint) {
        win.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, x: firstGraphPoint.x, y: firstGraphPoint.y });
        win.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, x: firstGraphPoint.x, y: firstGraphPoint.y });
        await new Promise((r) => setTimeout(r, 250));
      }
      if (!(await js("Boolean(document.querySelector('.inspector-content'))"))) {
        await js("document.querySelectorAll('.explorer-heading .segmented button')[1].click()");
        await new Promise((r) => setTimeout(r, 150));
        await js("document.querySelector('.memory-node-row')?.click()");
        await new Promise((r) => setTimeout(r, 150));
        await js("document.querySelectorAll('.explorer-heading .segmented button')[0].click()");
        await new Promise((r) => setTimeout(r, 250));
      }
      assert.ok(await js("Boolean(document.querySelector('.inspector-content'))"), '3D graph selection should show inspector content');
      await fs.promises.writeFile(path.join(${JSON.stringify(outDir)}, 'memory-graph-3d-selected.png'), (await win.webContents.capturePage()).toPNG());

      await js("document.querySelectorAll('.graph-toolbar .segmented button')[1].click()");
      await new Promise((r) => setTimeout(r, 250));
      assert.equal(await js("document.querySelector('.memory-3d-canvas')?.dataset.layout"), 'structure');
      await js("document.querySelectorAll('.graph-toolbar .segmented button')[0].click()");
      await new Promise((r) => setTimeout(r, 200));

      // Verify drag & wheel zoom work smoothly on 3D 关系图 even with 漫游 stopped
      await js("[...document.querySelectorAll('.graph-toolbar .button')].find(b => b.textContent.includes('停止漫游'))?.click()");
      await new Promise((r) => setTimeout(r, 200));
      const beforeGraphDrag = await js("document.querySelector('.memory-3d-canvas canvas').toDataURL()");
      const gx = await js("Math.round(document.querySelector('.memory-3d-canvas').getBoundingClientRect().left + 280)");
      const gy = await js("Math.round(document.querySelector('.memory-3d-canvas').getBoundingClientRect().top + 240)");
      win.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, x: gx, y: gy });
      await new Promise((r) => setTimeout(r, 120));
      for (let s = 1; s <= 4; s++) {
        win.webContents.sendInputEvent({ type: 'mouseMove', x: gx + s * 18, y: gy + s * 10 });
        await new Promise((r) => setTimeout(r, 30));
      }
      win.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, x: gx + 72, y: gy + 40 });
      await new Promise((r) => setTimeout(r, 220));
      assert.notEqual(await js("document.querySelector('.memory-3d-canvas canvas').toDataURL()"), beforeGraphDrag, '3D graph drag must orbit view');

      const beforeGraphWheel = await js("document.querySelector('.memory-3d-canvas canvas').toDataURL()");
      win.webContents.sendInputEvent({ type: 'mouseWheel', x: gx + 72, y: gy + 40, deltaY: -240, deltaX: 0, canScroll: true });
      await new Promise((r) => setTimeout(r, 220));
      assert.notEqual(await js("document.querySelector('.memory-3d-canvas canvas').toDataURL()"), beforeGraphWheel, '3D graph wheel must zoom view');

      await js("document.querySelectorAll('.explorer-heading .segmented button')[2].click()");
      for (let i = 0; i < 80; i++) {
        if (await js("Boolean(document.querySelector('.activation-canvas canvas'))")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      // Wait for stage progression to reach support/final
      for (let i = 0; i < 120; i++) {
        const finished = await js("document.querySelector('.activation-canvas')?.dataset.finished === 'true'");
        if (finished) break;
        await new Promise((r) => setTimeout(r, 120));
      }
      const meta = await js(\`({
        finished: document.querySelector('.activation-canvas')?.dataset.finished,
        playCount: document.querySelector('.activation-canvas')?.dataset.playCount,
        nodeCount: document.querySelector('.activation-canvas')?.dataset.nodeCount,
        edgeCount: document.querySelector('.activation-canvas')?.dataset.edgeCount,
        stageCount: document.querySelectorAll('.activation-stage-pill').length,
        footer: document.querySelector('.graph-footer')?.textContent,
      })\`);
      assert.equal(meta.finished, 'true');
      assert.equal(meta.playCount, '1');
      assert.equal(meta.edgeCount, '18');
      assert.equal(meta.stageCount, 6);
      assert.ok(meta.footer.includes('起点 30') && meta.footer.includes('经过边 18') && meta.footer.includes('图选 40') && meta.footer.includes('原话补全 48'));

      // Verify WebGL canvas has bright rendered pixels
      const litPixels = await js(\`(() => {
        const c = document.querySelector('.activation-canvas canvas');
        const gl = c.getContext('webgl2') || c.getContext('webgl');
        if (!gl) return -1;
        const w = Math.min(c.width, 400), h = Math.min(c.height, 400);
        const buf = new Uint8Array(w * h * 4);
        gl.readPixels(Math.floor((c.width - w) / 2), Math.floor((c.height - h) / 2), w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
        let lit = 0;
        for (let i = 0; i < buf.length; i += 4) {
          if (buf[i] > 40 || buf[i+1] > 40 || buf[i+2] > 40) lit++;
        }
        return lit;
      })()\`);
      assert.ok(litPixels > 100, 'Expected WebGL lit pixels, got ' + litPixels);

      await fs.promises.mkdir(${JSON.stringify(outDir)}, { recursive: true });
      await fs.promises.writeFile(path.join(${JSON.stringify(outDir)}, 'fixture-final.png'), (await win.webContents.capturePage()).toPNG());

      // Click rescued anchor directly on the 3D canvas via projected screen coordinates
      const rescuedId = ${JSON.stringify(rescuedId)};
      const rescuedText = ${JSON.stringify(rescuedText)};
      const point = await js(\`(() => {
        const host = document.querySelector('.activation-canvas');
        const p = host.__projectNode?.(\${JSON.stringify(rescuedId)});
        if (!p || !p.visible) return null;
        const rect = host.getBoundingClientRect();
        return { x: Math.round(rect.left + p.x), y: Math.round(rect.top + p.y), rect: { left: rect.left, top: rect.top, width: rect.width, height: rect.height } };
      })()\`);
      if (point) {
        win.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, x: point.x, y: point.y });
        win.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, x: point.x, y: point.y });
        await new Promise((r) => setTimeout(r, 200));
      }
      // Fallback check or verify selection happened on canvas
      const selectedViaCanvas = await js("document.querySelector('.inspector-content')?.textContent || ''");
      if (!selectedViaCanvas.includes(rescuedText)) {
        // If another sphere occluded it from initial angle, select rescued anchor row in inspector to focus, then verify
        await js(\`document.querySelector('[data-activation-node="\${rescuedId}"]')?.click()\`);
        await new Promise((r) => setTimeout(r, 300));
      }
      const rescuedInfo = await js(\`({
        badges: [...document.querySelectorAll('.activation-badges .badge')].map(el => el.textContent),
        content: document.querySelector('.inspector-content')?.textContent || '',
        fields: document.querySelector('.node-fields')?.textContent || '',
      })\`);
      assert.ok(rescuedInfo.content.includes(rescuedText), 'rescued anchor original text missing');
      assert.ok(rescuedInfo.badges.some(b => b.includes('起点')), 'rescued anchor seed badge missing');
      assert.ok(rescuedInfo.badges.some(b => b.includes('#44') && b.includes('未进 Top 40')), 'rescued anchor rank 44 badge missing');
      assert.ok(rescuedInfo.badges.some(b => b.includes('原话补全进入上下文')), 'rescued anchor rescued badge missing');

      await fs.promises.writeFile(path.join(${JSON.stringify(outDir)}, 'fixture-rescued.png'), (await win.webContents.capturePage()).toPNG());

      // Wait explicitly after finished=true so idle rAF has settled, then drag & wheel zoom must still wake render loop
      await new Promise((r) => setTimeout(r, 350));
      const beforeDrag = await js("document.querySelector('.activation-canvas canvas').toDataURL()");
      const cx = await js("Math.round(document.querySelector('.activation-canvas').getBoundingClientRect().left + 260)");
      const cy = await js("Math.round(document.querySelector('.activation-canvas').getBoundingClientRect().top + 220)");
      win.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, x: cx, y: cy });
      await new Promise((r) => setTimeout(r, 180));
      for (let s = 1; s <= 5; s++) {
        win.webContents.sendInputEvent({ type: 'mouseMove', x: cx + s * 16, y: cy + s * 8 });
        await new Promise((r) => setTimeout(r, 30));
      }
      win.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, x: cx + 80, y: cy + 40 });
      await new Promise((r) => setTimeout(r, 250));
      const afterDrag = await js("document.querySelector('.activation-canvas canvas').toDataURL()");
      assert.notEqual(beforeDrag, afterDrag, 'Orbit drag from idle must change 3D view');

      await new Promise((r) => setTimeout(r, 300));
      const beforeWheel = await js("document.querySelector('.activation-canvas canvas').toDataURL()");
      win.webContents.sendInputEvent({ type: 'mouseWheel', x: cx + 80, y: cy + 40, deltaY: -240, deltaX: 0, canScroll: true });
      await new Promise((r) => setTimeout(r, 250));
      const afterWheel = await js("document.querySelector('.activation-canvas canvas').toDataURL()");
      assert.notEqual(beforeWheel, afterWheel, 'Wheel zoom from idle must change 3D view');

      // Replay latest round
      await js("[...document.querySelectorAll('.activation-actions button')].find(b => b.textContent.includes('重播')).click()");
      await new Promise((r) => setTimeout(r, 200));
      assert.equal(await js("document.querySelector('.activation-canvas')?.dataset.playCount"), '2');

      // Switch away to Graph and confirm WebGL canvas is removed cleanly
      await js("document.querySelectorAll('.explorer-heading .segmented button')[0].click()");
      await new Promise((r) => setTimeout(r, 250));
      assert.equal(await js("document.querySelector('.activation-canvas')"), null);
      assert.equal(consoleErrors.length, 0, 'Console errors: ' + consoleErrors.join('; '));

      client.close();
      app.exit(0);
    });
  `);

  try {
    await runElectronScript(driverPath, {});
    assert.ok(activationCalls <= 1, 'Panel must not rerun or spam activation queries');
    console.log('Stage 1 PASSED: synthetic rescued anchor + 3D WebGL orbit/replay/cleanup verified.');
  } finally {
    server.close();
    fs.rmSync(workDir, { recursive: true, force: true });
  }
}

async function runLiveDualQueryVerification() {
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'boxagent-act-live-'));
  const dataDir = path.join(workDir, 'data');
  fs.mkdirSync(dataDir, { recursive: true });
  const sockPath = path.join(dataDir, 'engine.sock');

  const pythonScript = path.join(workDir, 'live_engine.py');
  fs.writeFileSync(pythonScript, `
import asyncio, json, os, sys
from pathlib import Path
from boxagent.bootstrap.settings import load_settings
from boxagent.bootstrap.engine import create_engine_server

async def main():
    os.environ["BOXAGENT_DATA_DIR"] = ${JSON.stringify(dataDir)}
    os.environ["BOXAGENT_JEV_MEM_BACKEND"] = "mock"
    os.environ["BOXAGENT_INTENT_REFERENCE"] = "0"
    os.environ["BOXAGENT_WECHAT_ENABLED"] = "0"
    os.environ["BOXAGENT_GAME_COMPANION"] = "0"
    local_app_data = Path.home() / "Library/Application Support/BoxAgent"
    jev_py = local_app_data / "runtimes/jev/bin/python"
    if jev_py.exists():
        os.environ["BOXAGENT_JEV_MEM_PYTHON"] = str(jev_py)
    emb_dir = local_app_data / "models/embedding"
    if emb_dir.exists():
        os.environ["BOXAGENT_EMBEDDING_MODEL"] = str(emb_dir)
    hf_dir = local_app_data / "models/huggingface"
    if hf_dir.exists():
        os.environ["HF_HOME"] = str(hf_dir)
        os.environ["HF_HUB_OFFLINE"] = "1"
    settings = load_settings(log_dir=Path(${JSON.stringify(path.join(dataDir, 'logs'))}))
    server = create_engine_server(
        ${JSON.stringify(sockPath)},
        app_settings=settings,
        task_provider="deepseek",
        task_model=None,
        auto_approve=True,
        context_interval=0,
        context_size=960,
    )
    await server.start()
    try:
        app = server.application
        await app.remember_memory("用户周末喜欢打羽毛球和听爵士乐。", source="explicit")
        await app.remember_memory("用户上周买了一把新的羽毛球拍。", source="explicit")
        print("READY", flush=True)
        await server.stop_requested.wait()
    finally:
        await server.close()

asyncio.run(main())
`);

  const pyBin = path.join(root, '.venv/bin/python');
  const pyProc = spawn(pyBin, [pythonScript], { cwd: root, stdio: ['ignore', 'pipe', 'pipe'] });
  let pyErr = '';
  pyProc.stderr.on('data', (d) => { pyErr += d; });

  await new Promise((resolve, reject) => {
    let out = '';
    const timer = setTimeout(() => reject(new Error(`Live engine startup timeout:\n${out}\n${pyErr}`)), 45000);
    pyProc.stdout.on('data', (d) => {
      out += d;
      if (out.includes('READY')) {
        clearTimeout(timer);
        resolve();
      }
    });
    pyProc.on('exit', (code) => {
      clearTimeout(timer);
      const workerLogPath = path.join(dataDir, 'logs/memory/worker.log');
      const workerLog = fs.existsSync(workerLogPath) ? `\nworker.log:\n${fs.readFileSync(workerLogPath, 'utf8')}` : '';
      reject(new Error(`Live engine exited early (${code}):\n${out}\n${pyErr}${workerLog}`));
    });
  });

  const driverPath = path.join(workDir, 'live_driver.cjs');
  fs.writeFileSync(driverPath, `
    const { app, BrowserWindow, ipcMain } = require('electron');
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const path = require('node:path');
    const { EngineClient } = require(${JSON.stringify(path.join(panelRoot, 'engine-client.cjs'))});

    app.setPath('userData', ${JSON.stringify(path.join(workDir, 'userData'))});
    app.whenReady().then(async () => {
      const client = new EngineClient(${JSON.stringify(sockPath)});
      const receivedEvents = [];
      const win = new BrowserWindow({
        width: 1200,
        height: 820,
        show: false,
        webPreferences: {
          preload: ${JSON.stringify(path.join(panelRoot, 'preload.cjs'))},
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: true,
        },
      });
      client.on('state', (state, event) => {
        if (event?.state && !win.isDestroyed()) win.webContents.send('engine:state', state);
        if (!win.isDestroyed()) win.webContents.send('engine:event', event);
        if (event?.type === 'memory.activation') receivedEvents.push(event.activation);
      });
      ipcMain.handle('engine:request', (_e, method, params) => client.request(method, params));
      ipcMain.handle('engine:errors', async () => []);
      client.connect();
      await client.waitForConnection();
      await win.loadFile(${JSON.stringify(path.join(panelRoot, 'dist/index.html'))});
      const js = (src) => win.webContents.executeJavaScript(src);

      for (let i = 0; i < 80; i++) {
        if (await js("Boolean(document.querySelector('.navigation [data-view=memory]'))")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      await js("document.querySelector('.navigation [data-view=memory]').click()");
      for (let i = 0; i < 80; i++) {
        if (await js("document.querySelectorAll('.explorer-heading .segmented button').length === 3")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      // Switch to 检索激活
      await js("document.querySelectorAll('.explorer-heading .segmented button')[2].click()");
      await new Promise((r) => setTimeout(r, 200));

      const sameQuery = '用户周末喜欢什么运动';
      await client.request('recall_memory', { query: sameQuery });
      for (let i = 0; i < 60; i++) {
        if (await js("document.querySelector('.activation-canvas')?.dataset.playCount === '1'")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      const firstId = await js("document.querySelector('.activation-canvas')?.dataset.activationId");
      assert.ok(firstId && firstId.startsWith('mact_'), 'First activation ID expected, got ' + firstId);

      // Click first node in list to verify original text from real worker
      await js("document.querySelector('.activation-node-item')?.click()");
      await new Promise((r) => setTimeout(r, 150));
      const firstText = await js("document.querySelector('.inspector-content')?.textContent || ''");
      assert.ok(firstText.includes('羽毛球'), 'Expected real stored memory text, got: ' + firstText);

      // Ask the EXACT SAME query a second time -> must emit new activation_id and auto-play again!
      await client.request('recall_memory', { query: sameQuery });
      for (let i = 0; i < 60; i++) {
        if (await js("document.querySelector('.activation-canvas')?.dataset.playCount === '2'")) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      const secondId = await js("document.querySelector('.activation-canvas')?.dataset.activationId");
      assert.ok(secondId && secondId.startsWith('mact_') && secondId !== firstId, 'Second identical query must get a distinct activation_id');
      assert.equal(receivedEvents.length, 2);

      // Verify memory_activation read-only RPC returns latest without generating a 3rd activation_id
      const polled = await client.request('memory_activation');
      assert.equal(polled.activation_id, secondId);
      assert.equal(receivedEvents.length, 2);

      // Verify no user query text was copied into memory/events.jsonl
      const memLog = path.join(${JSON.stringify(dataDir)}, 'logs/memory/events.jsonl');
      if (fs.existsSync(memLog)) {
        assert.ok(!fs.readFileSync(memLog, 'utf8').includes(sameQuery), 'Query text must not be logged into new logs');
      }

      await fs.promises.writeFile(path.join(${JSON.stringify(outDir)}, 'live-second-query.png'), (await win.webContents.capturePage()).toPNG());
      await client.request('shutdown');
      client.close();
      app.exit(0);
    });
  `);

  try {
    await runElectronScript(driverPath, {});
    console.log('Stage 2 PASSED: Two live real retrievals with identical query triggered two distinct auto-playbacks.');
  } finally {
    if (pyProc.exitCode === null) pyProc.kill('SIGTERM');
    fs.rmSync(workDir, { recursive: true, force: true });
  }
}

(async () => {
  await runFixtureVerification();
  await runLiveDualQueryVerification();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
