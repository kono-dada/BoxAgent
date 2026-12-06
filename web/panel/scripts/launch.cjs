// Local product bundle: keep dependency-owned Electron.app untouched.
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { execFileSync, spawn } = require("node:child_process");
const panel = path.resolve(__dirname, "..");
const root = path.resolve(panel, "../..");

const DEFAULT_LOCAL_SIGN_IDENTITY = "BoxAgent Local Dev";

function parseCodeSigningIdentities(output) {
  const identities = [];
  for (const line of String(output || "").split(/\r?\n/)) {
    const match = line.match(/^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"([^"]+)"/);
    if (match) identities.push({ sha1: match[1], name: match[2] });
  }
  return identities;
}

function listKeychainIdentities() {
  try {
    const output = execFileSync("/usr/bin/security", ["find-identity", "-v", "-p", "codesigning"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    return parseCodeSigningIdentities(output);
  } catch {
    return [];
  }
}

function resolveSigningIdentity({ env = process.env, findIdentities = listKeychainIdentities } = {}) {
  const safeFind = () => {
    try {
      const items = findIdentities();
      return Array.isArray(items) ? items : [];
    } catch {
      return [];
    }
  };
  const explicit = String(env.BOXAGENT_SIGN_IDENTITY || "").trim();
  if (explicit) {
    if (explicit === "-") return { identity: "-", stampKey: "-" };
    const lower = explicit.toLowerCase();
    const match = safeFind().find((item) => item.name === explicit || item.sha1.toLowerCase() === lower);
    if (match) return { identity: match.sha1, stampKey: `${match.sha1}:${match.name}` };
    return { identity: explicit, stampKey: explicit };
  }
  const localDev = safeFind().find((item) => item.name === DEFAULT_LOCAL_SIGN_IDENTITY);
  if (localDev) return { identity: localDev.sha1, stampKey: `${localDev.sha1}:${localDev.name}` };
  return { identity: "-", stampKey: "-" };
}

function prepare() {
  if (process.platform !== "darwin") return require("electron");
  const source = path.join(panel, "node_modules/electron/dist/Electron.app");
  const directory = path.join(root, ".runtime/desktop");
  const bundle = path.join(directory, "BoxAgent.app");
  const executable = path.join(bundle, "Contents/MacOS/BoxAgent");
  const icon = path.join(panel, "public/brand/boxagent.icns");
  const wakeSource = path.join(__dirname, "wake-listener.swift");
  const signing = resolveSigningIdentity();
  const stamp = crypto
    .createHash("sha256")
    .update(fs.readFileSync(__filename))
    .update(fs.readFileSync(path.join(source, "Contents/Info.plist")))
    .update(fs.readFileSync(icon))
    .update(fs.readFileSync(wakeSource))
    .update(signing.stampKey)
    .digest("hex");
  fs.mkdirSync(directory, { recursive: true });
  const marker = path.join(directory, "bundle-version");
  if (
    fs.existsSync(executable) &&
    fs.existsSync(marker) &&
    fs.readFileSync(marker, "utf8") === stamp
  )
    return executable;
  const stage = fs.mkdtempSync(path.join(directory, "prepare-"));
  try {
    const candidate = path.join(stage, "BoxAgent.app");
    // APFS clones keep runtime duplication cheap; copy is limited to the local cache.
    execFileSync("/bin/cp", ["-cR", source, candidate]);
    const info = path.join(candidate, "Contents/Info.plist");
    for (const [key, value] of Object.entries({
      CFBundleDisplayName: "BoxAgent Dev",
      CFBundleName: "BoxAgent Dev",
      CFBundleExecutable: "BoxAgent",
      CFBundleIdentifier: "com.boxagent.desktop.dev",
      CFBundleIconFile: "boxagent.icns",
      LSApplicationCategoryType: "public.app-category.productivity",
      NSCameraUsageDescription: "开启视频通话后，将摄像头画面发送至千问以进行视觉对话；关闭即停止，不在本机录像。",
    }))
      execFileSync("/usr/libexec/PlistBuddy", ["-c", `Set :${key} ${value}`, info]);
    execFileSync("/usr/libexec/PlistBuddy", [
      "-c", "Add :NSSpeechRecognitionUsageDescription string 语音唤醒开启时，在本机识别当前角色名称。",
      "-c", "Set :NSMicrophoneUsageDescription 使用麦克风进行本机语音唤醒和语音对话。",
      "-c", "Add :NSAppleEventsUsageDescription string 通过桌面执行组件完成你请求的应用操作。",
      info,
    ]);
    fs.renameSync(
      path.join(candidate, "Contents/MacOS/Electron"),
      path.join(candidate, "Contents/MacOS/BoxAgent"),
    );
    fs.copyFileSync(
      icon,
      path.join(candidate, "Contents/Resources/boxagent.icns"),
    );
    execFileSync("/usr/bin/swiftc", [wakeSource, "-o", path.join(candidate, "Contents/MacOS/BoxAgentWakeListener")]);
    execFileSync(
      "/usr/bin/codesign",
      ["--force", "--deep", "--sign", signing.identity, candidate],
      { stdio: ["ignore", "ignore", "pipe"] },
    );
    fs.rmSync(bundle, { recursive: true, force: true });
    fs.renameSync(candidate, bundle);
    fs.writeFileSync(marker, stamp);
    return executable;
  } finally {
    fs.rmSync(stage, { recursive: true, force: true });
  }
}

if (require.main === module) {
  try {
    const executable = prepare();
    if (process.argv.includes("--prepare")) {
      console.log(executable);
    } else {
      const child = spawn(executable, [panel, ...process.argv.slice(2)], {
        stdio: "inherit",
      });
      child.on("error", (error) => {
        console.error(error.message);
        process.exitCode = 1;
      });
      for (const signal of ["SIGINT", "SIGTERM"])
        process.on(signal, () => child.kill(signal));
      child.on("exit", (code, signal) => {
        process.exitCode = code ?? (signal ? 1 : 0);
      });
    }
  } catch (error) {
    console.error(`BoxAgent 启动准备失败：${error.message}`);
    process.exitCode = 1;
  }
}

module.exports = {
  DEFAULT_LOCAL_SIGN_IDENTITY,
  parseCodeSigningIdentities,
  resolveSigningIdentity,
  prepare,
};
