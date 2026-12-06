const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { EventEmitter } = require('node:events');
const { PassThrough } = require('node:stream');
const { WakeWord } = require('../desktop/wake-word.cjs');

function fixture() {
  const children = [], timers = [], diagnostics = [], phraseArgs = [];
  const listener = new WakeWord({ onError() {}, onWake() {}, onDiagnostic: event => diagnostics.push(event),
    spawnListener(_helper, args) {
      phraseArgs.push(args);
      const child = new EventEmitter();
      child.stdout = new PassThrough(); child.stderr = new PassThrough();
      child.kill = () => { child.killed = true; };
      children.push(child); return child;
    },
    schedule(callback, delay) { const timer = { callback, delay }; timers.push(timer); return timer; },
    cancel(timer) { if (timer) timer.cancelled = true; },
  });
  listener.sync(true);
  return { listener, children, timers, diagnostics, phraseArgs };
}

test('the wake helper starts with coco', () => {
  const { phraseArgs } = fixture();
  assert.deepEqual(phraseArgs, [['coco']]);
});

test('a wake helper failure retries once without permanently disabling wake', () => {
  const { listener, children, timers, diagnostics } = fixture();
  children[0].pid = 100;
  children[0].emit('spawn');
  children[0].stderr.write('microphone unavailable');
  children[0].emit('close', 1);
  assert.deepEqual(diagnostics, [
    { event: 'listener.started', pid: 100 },
    { event: 'listener.failed', code: 1, signal: undefined, detail: 'microphone unavailable' },
  ]);
  assert.equal(listener.enabled, true);
  for (let i = 0; i < 10; i++) listener.sync(true);
  assert.equal(children.length, 1);
  assert.equal(timers[0].delay, 2000);
  timers[0].callback();
  assert.equal(children.length, 2);
  children[1].emit('close', 1);
  assert.equal(timers[1].delay, 4000);
  listener.setEnabled(false);
  assert.equal(timers[1].cancelled, true);
  timers[1].callback();
  assert.equal(children.length, 2);
});

test('starting a voice session cancels a queued wake restart', () => {
  const { listener, children, timers } = fixture();
  children[0].emit('close', 1);
  listener.sync(false);
  assert.equal(timers[0].cancelled, true);
  timers[0].callback();
  assert.equal(children.length, 1);
  listener.sync(true);
  assert.equal(children.length, 2);
});

test('WakeWord forwards input device selection diagnostics without triggering wake', async () => {
  let woken = 0;
  const children = [], diagnostics = [];
  const listener = new WakeWord({
    onError() {},
    onWake() { woken += 1; },
    onDiagnostic: event => diagnostics.push(event),
    spawnListener() {
      const child = new EventEmitter();
      child.stdout = new PassThrough();
      child.stderr = new PassThrough();
      child.kill = () => { child.killed = true; };
      children.push(child);
      return child;
    },
  });
  listener.sync(true);
  children[0].pid = 202;
  children[0].emit('spawn');
  children[0].stdout.write('input:{"deviceId":42,"name":"MacBook Air麦克风","transport":"builtin","avoidedBluetooth":true,"fallbackToDefault":false}\n');
  children[0].stdout.write('input:{malformed\n');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(woken, 0);
  assert.deepEqual(diagnostics, [
    { event: 'listener.started', pid: 202 },
    {
      event: 'listener.input',
      deviceId: 42,
      name: 'MacBook Air麦克风',
      transport: 'builtin',
      avoidedBluetooth: true,
      fallbackToDefault: false,
    },
  ]);
});

test('macOS wake listener input selector avoids Bluetooth without changing non-Bluetooth defaults', { skip: process.platform !== 'darwin' }, () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'boxagent-wake-test-'));
  const binary = path.join(dir, 'BoxAgentWakeListener');
  const swiftSource = path.join(__dirname, '../scripts/wake-listener.swift');
  const swiftArgs = process.arch === 'arm64'
    ? ['-target', 'arm64-apple-macos14.0', swiftSource, '-o', binary]
    : [swiftSource, '-o', binary];
  try {
    execFileSync('/usr/bin/swiftc', swiftArgs, { encoding: 'utf8' });

    const selectInput = payload => JSON.parse(execFileSync(binary, ['--select-input-json'], {
      input: JSON.stringify(payload),
      encoding: 'utf8',
    }));

    assert.deepEqual(selectInput({
      devices: [
        { id: 10, name: 'AirPods Pro', transport: 'bluetooth', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 20, name: '“LeonIphone”的麦克风', transport: 'unknown', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 30, name: 'BlackHole 2ch', transport: 'virtual', isDefault: false, isAlive: true, inputChannels: 2, isMuted: false },
        { id: 40, name: 'MacBook Air麦克风', transport: 'builtin', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
      ],
    }), { avoidedBluetooth: true, selectedId: 40, selectedName: 'MacBook Air麦克风' });

    assert.deepEqual(selectInput({
      devices: [
        { id: 10, name: 'AirPods Pro', transport: 'bluetooth', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 40, name: 'MacBook Air麦克风', transport: 'builtin', isDefault: false, isAlive: true, inputChannels: 1, isMuted: true },
        { id: 50, name: 'USB Condenser Mic', transport: 'usb', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 60, name: 'iPhone Continuity', transport: 'continuity', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
      ],
    }), { avoidedBluetooth: true, selectedId: 50, selectedName: 'USB Condenser Mic' });

    assert.deepEqual(selectInput({
      devices: [
        { id: 11, name: 'BLE Headset', transport: 'bluetooth-le', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 20, name: 'iPhone Mic', transport: 'unknown', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 30, name: 'BlackHole 2ch', transport: 'virtual', isDefault: false, isAlive: true, inputChannels: 2, isMuted: false },
      ],
    }), { avoidedBluetooth: false, selectedId: null, selectedName: null });

    assert.deepEqual(selectInput({
      devices: [
        { id: 50, name: 'EarPods麦克风', transport: 'usb', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 40, name: 'MacBook Air麦克风', transport: 'builtin', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
      ],
    }), { avoidedBluetooth: false, selectedId: null, selectedName: null });

    assert.deepEqual(selectInput({
      devices: [
        { id: 40, name: 'MacBook Air麦克风', transport: 'builtin', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
      ],
    }), { avoidedBluetooth: false, selectedId: null, selectedName: null });

    assert.deepEqual(selectInput({
      avoidBluetooth: false,
      devices: [
        { id: 10, name: 'AirPods Pro', transport: 'bluetooth', isDefault: true, isAlive: true, inputChannels: 1, isMuted: false },
        { id: 40, name: 'MacBook Air麦克风', transport: 'builtin', isDefault: false, isAlive: true, inputChannels: 1, isMuted: false },
      ],
    }), { avoidedBluetooth: false, selectedId: null, selectedName: null });

    const live = JSON.parse(execFileSync(binary, ['--describe-input'], { encoding: 'utf8' }));
    assert.equal(Array.isArray(live.devices), true);
    assert.equal(typeof live.avoidedBluetooth, 'boolean');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
