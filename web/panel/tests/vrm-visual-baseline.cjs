// Reproduce the same three poses with the production renderer, at native density.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { nativeImage } = require('electron');

function croppedAvatar(image) {
  const { width, height } = image.getSize();
  const pixels = image.toBitmap();
  let left = width, right = -1, top = height, bottom = -1;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (pixels[(y * width + x) * 4 + 3] === 0) continue;
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    }
  }
  assert(left > 0 && top > 0 && right < width - 1 && bottom < height - 1,
    'The avatar and shadow must not touch the render edge');
  assert(right - left > 30 && bottom - top > 60, 'Rendered character must be visible');
  return image.crop({ x: left, y: top, width: right - left + 1, height: bottom - top + 1 });
}

async function captureVisualBaseline(stage, output, reference) {
  const viewer = stage.webContents.mainFrame.frames[0];
  const run = source => viewer.executeJavaScript(source);
  assert(await run('window.visualBaselineFrozen === true'), 'fixture clock was not installed');
  await run(`(async () => { await pet.perform('greeting'); pet.preview('idle', 0); })()`);
  const manifest = {
    electron: process.versions.electron,
    poses: {},
  };
  const expected = reference
    ? JSON.parse(fs.readFileSync(path.join(reference, 'manifest.json'), 'utf8')) : null;
  fs.mkdirSync(output, { recursive: true });
  for (const [name, pose] of [
    ['idle', "pet.preview('idle', .35)"],
    ['speaking', "pet.preview('speaking', .45)"],
    ['greeting', "await pet.perform('greeting'); pet.advance(.55)"],
  ]) {
    await run(`(async () => { ${pose}; })()`);
    const image = nativeImage.createFromDataURL(await run('pet.screenshot()'));
    const crop = croppedAvatar(image);
    const file = `${name}.png`;
    fs.writeFileSync(path.join(output, file), crop.toPNG());
    const stageImage = await stage.webContents.capturePage();
    croppedAvatar(stageImage);  // Catch clipping at a window boundary as well as inside the canvas.
    fs.writeFileSync(path.join(output, `${name}-stage.png`), stageImage.toPNG());
    const metrics = await run(`(() => {
      const canvas = document.querySelector('canvas');
      return {
        scale: devicePixelRatio, width: canvas.clientWidth, height: canvas.clientHeight,
        lighting: pet.debug().lighting,
      };
    })()`);
    assert.equal(image.getSize().width, Math.floor(metrics.width * Math.min(metrics.scale, 2)));
    assert.equal(image.getSize().height, Math.floor(metrics.height * Math.min(metrics.scale, 2)));
    manifest.poses[name] = { size: crop.getSize(), ...metrics };
    if (reference) {
      assert.deepEqual(manifest.poses[name], expected.poses[name], `${name} render settings changed`);
      const baseline = nativeImage.createFromPath(path.join(reference, file));
      assert.deepEqual(crop.getSize(), baseline.getSize(), `${name} avatar extent changed`);
      assert(crop.toBitmap().equals(baseline.toBitmap()), `${name} avatar/shadow pixels changed`);
    }
  }
  fs.writeFileSync(path.join(output, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  console.log(reference ? 'VRM baseline: exact RGBA match in all three poses' : 'VRM baseline saved');
}

module.exports = { captureVisualBaseline };
