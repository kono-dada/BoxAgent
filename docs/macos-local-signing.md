# macOS 本地开发包稳定签名指南（避免重复授予系统权限）

## 为什么需要固定本地证书？

在源码开发阶段，BoxAgent 会通过 [launch.cjs](../web/panel/scripts/launch.cjs) 在 `.runtime/desktop/BoxAgent.app` 组装本机运行 bundle。

- **未配置固定证书时**：默认使用临时签名（`codesign --sign -`）。临时签名没有固定证书身份，macOS TCC 只能按二进制哈希（`cdhash`）记录授权。一旦修改 `wake-listener.swift`、图标或宿主脚本触发重编，系统就会将其视为“全新应用”，导致**麦克风、语音识别、屏幕录制和辅助功能**权限全部重置，不得不重新授权。
- **配置 `BoxAgent Local Dev` + 开发版独立 Bundle ID 后**：[launch.cjs](../web/panel/scripts/launch.cjs) 会把本地运行包标记为独立身份（`com.boxagent.desktop.dev`，显示名 `BoxAgent Dev`），彻底避免与正式安装版 `/Applications/BoxAgent.app`（`com.boxagent.desktop`）互相覆盖 TCC 记录；同时 Designated Requirement 会固定为「开发版 Bundle ID + 自签名证书指纹」，只要证书不变，后续增量重编无需重复授权。

> [!IMPORTANT]
> **系统安全边界与按需授权**：macOS 的麦克风、语音识别、录屏与辅助功能权限（TCC）由操作系统保护，任何应用和脚本都无法静默自动开启。配置固定本地证书的作用是让你**首次只需授权一次**，而不是跳过首次授权；且源码模式启动时不强制弹阻塞框，可随时按 `⌘ + ,`（或打开「伙伴控制台 → 设置 → 语音与桌面」）在常驻权限卡片里逐项按需授权。

---

## 第一步：在钥匙串访问创建「BoxAgent Local Dev」证书

1. 打开 macOS 自带的 **钥匙串访问（Keychain Access）**。
2. 在窗口左侧默认钥匙串列表中点选 **「登录」**（不要停留在只读的「系统根证书」）。
3. 点击屏幕**最顶部系统菜单栏**左上角  旁的 **`钥匙串访问` → `证书助理` → `创建证书…`**（注意：该入口位于顶部全局菜单栏，不在应用窗口内部）。
4. 在弹窗中按如下配置创建：
   - **名称**：`BoxAgent Local Dev`（区分大小写，与 [launch.cjs](../web/panel/scripts/launch.cjs) 默认查找名一致）
   - **身份类型**：`自签名根证书`
   - **证书类型**：**`代码签名`**
   - 连续点击 **创建** → **继续** → **完成**（保存在「登录」钥匙串）。

---

## 第二步：设为信任（关键避坑）

刚创建的自签证书默认不被代码签名策略信任，必须手动设为信任并正确保存：

1. 在钥匙串访问左侧选中 **「登录」**，顶部标签切换到 **「我的证书」**。
2. 双击 **`BoxAgent Local Dev`**，展开 **「信任」** 折叠栏。
3. 将第一项 **「使用此证书时」**（或「代码签名」）修改为 **「始终信任」**。
4. **必须点击该详情小窗口左上角的红色 `×` 关闭按钮** —— 下拉选择本身不会自动落盘，只有关闭窗口并按提示输入密码或 Touch ID 后，信任设置才会真正写入钥匙串。

---

## 第三步：验证证书已就绪

在终端执行：

```bash
security find-identity -v -p codesigning
```

预期能看到类似输出（`1 valid identities found`）：

```text
  1) <SHA1> "BoxAgent Local Dev"
     1 valid identities found
```

### 排查常见未生效问题

如果上面输出 `0 valid identities found`，先不带 `-v` 查看：

```bash
security find-identity -p codesigning
security dump-trust-settings
```

- 若看到 `CSSMERR_TP_NOT_TRUSTED`，且 `dump-trust-settings` 里没有 `BoxAgent Local Dev`：说明第二步选完「始终信任」后没有点击窗口左上角红色 `×` 并通过密码/Touch ID 保存，重新打开证书设一次信任并关窗保存即可。

---

## 第四步：构建验证与日常使用

[launch.cjs](../web/panel/scripts/launch.cjs) 的身份解析顺序如下：

1. 若设置了环境变量 `BOXAGENT_SIGN_IDENTITY`（证书名称或 40 位 SHA-1；显式传 `-` 可强制临时签名），优先使用该配置；
2. 否则自动查找本机钥匙串中名为 **`BoxAgent Local Dev`** 的有效代码签名证书（不会自动误选其他无关开发者证书）；
3. 若本机未建该证书，才优雅回退为临时签名 `-`。

选中的签名标识会写入 `.runtime/desktop/bundle-version` 指纹。首次建好证书并运行准备脚本时，macOS 会弹出「`codesign` 想要使用您钥匙串中储存的机密信息」提示框，点 **「始终允许」**（避免以后每次重编再输入密码）后，以后即可静默自动重签：

```bash
node web/panel/scripts/launch.cjs --prepare
codesign -dv --verbose=2 .runtime/desktop/BoxAgent.app
codesign -dr - .runtime/desktop/BoxAgent.app
codesign --verify --deep --strict .runtime/desktop/BoxAgent.app
```

确认重点：
- `codesign -dv --verbose=2` 中包含 `Authority=BoxAgent Local Dev` 与 `Identifier=com.boxagent.desktop.dev`；
- `codesign -dr -` 中不再包含随构建变化的 `cdhash`，而是绑定 `identifier "com.boxagent.desktop.dev"` 与 `certificate leaf = H"<SHA1>"`；
- `--verify --deep --strict` 退出码为 `0`。

接下来通过 `./scripts/run-pet.sh`（或你的启动脚本）拉起 BoxAgent：启动过程不会强制弹阻塞权限框，你可以随时按 `⌘ + ,` 或打开 **「伙伴控制台 → 设置 → 语音与桌面」**，在常驻的「系统权限（macOS）」卡片中按需点击 **前往授权** 完成这一次授权；之后修改代码重编开发包就会保留已有系统权限。

---

## 迁移避坑：系统设置里开关亮着却仍提示未授权（旧签名幽灵条目）

如果切换证书前已经给旧的临时签名版授权过，macOS 隐私设置里常会出现“**开关看着是绿的，但应用仍然提示未授权**”的情况：

- **原因**：macOS TCC 数据库会把权限绑在 Bundle ID + 代码签名要求（`csreq`）上；界面只展示应用名和开关，既不显示旧条目绑定的还是旧临时哈希，也不会在“关掉重开”时刷新 `csreq`。
- **方法 A（命令一键清理，推荐）**：
  ```bash
  tccutil reset All com.boxagent.desktop.dev
  ```
  > 当前开发包与安装版 `/Applications/BoxAgent.app`（`com.boxagent.desktop`）已隔离 Bundle ID，清掉 `com.boxagent.desktop.dev` 不会影响安装版。如果此前还留有 `com.boxagent.desktop` 下的旧开发版残留且确认需要清理，可再执行一次 `tccutil reset All com.boxagent.desktop`。
- **方法 B（在系统设置手动替换）**：
  1. 打开 **系统设置 → 隐私与安全性 → 录屏与系统录音**（及 **辅助功能**）；
  2. 选中旧的 `BoxAgent Dev`（或 `BoxAgent`）行，点击列表左下角 **`−`** 彻底删除旧记录；
  3. 再回到控制台按 `⌘ + ,` 点击对应项目的 **`前往授权`**（或用 **`+`** 选中 `.runtime/desktop/BoxAgent.app`）后退出重开。

---

> 正式对外打包分发（DMG、公证、Gatekeeper 与正式 `Developer ID` 签名）不属于本指南范围，请参考 [macOS 分发与安装文档](macos-distribution.md)。
