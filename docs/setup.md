# 本机环境准备

BoxAgent 的源码安装面向 Apple Silicon macOS。以下规范对应当前安装入口（2026-10-12）；现有机器已验证视觉环境重建和控制台安装/构建，尚未完成全新机器的完整安装与系统授权验收。

## 目录与依赖规则

源码、共享资产、依赖锁和安装脚本提交到 Git；桌面宿主的 Python 项目环境在被忽略的 `.venv/`，本机运行组件、缓存、下载模型和源码启动的默认用户数据在 `.runtime/`，凭据只放在 `.env.local`。

| 路径 | 内容 | 管理规则 |
| --- | --- | --- |
| `.runtime/python/` | uv 管理的 Python 3.12.9 及本地命令链接 | 重建，不移动已有虚拟环境 |
| `.venv/` | 桌宠宿主与 Python 开发工具 | 用 `uv sync --locked` 同步 `pyproject.toml` 和 `uv.lock` |
| `.runtime/uv-cache/` | uv 缓存 | 安装与启动共用，可重新下载 |
| `.runtime/vision-venv/` | MLX 视觉环境 | 使用 `scripts/requirements/vision.lock.txt` 精确同步 |
| `.runtime/jev-mem-venv/` | 独立记忆环境 | 使用 `scripts/requirements/jev-mem.lock.txt` 精确同步 |
| `.runtime/cache/` | Hugging Face、XDG 缓存 | 由统一入口设置路径 |
| `.runtime/models/` | 本地视觉模型 | 下载后逐文件校验仓库中的 SHA256 清单 |
| `.runtime/aoq-sdk/1.3.0/` | AOQ Framework 与下载包 | 固定版本及压缩包 SHA256 |
| `.runtime/codex-0.153.0/` | Codex 与同版本工具宿主 | 从官方发布获取，并检查签名 |
| `.runtime/pet/`、`.runtime/pets/` | 会话、记忆、Skill、人格、设置、个人形象 | 用户数据，不能当缓存清理 |
| `.runtime/checks/` | 自动化检查产物 | 可在确认没有检查运行后清理 |
| `.runtime/private/` | 历史用户记录及私人原稿 | 只保存在本机，不提交 |

视觉与记忆依赖锁是从现有可用环境导出的完整固定版本清单，适用于 Python 3.12.9 / Apple Silicon macOS；不包含软件包文件哈希，也不宣称支持其他平台。更新依赖时显式修改清单并重跑检查，不在日常安装中自动升级。

安装与启动脚本共用 `scripts/runtime-env.sh`。路径优先级是进程环境、`.env.local`、仓库默认值；`.env.local` 只读取指定变量的字面值，不执行命令，也不展开 `$HOME` 或 `$(...)`。覆盖路径时填写绝对路径，示例见 `.env.local.example`。

安装入口保留 Python 3.12.9 的基准版本；日常启动接受已安装的 Python 3.12.x，包括本机已验证的 3.12.12。`启动桌宠.command`（Finder 双击或终端执行）调用 `scripts/run-pet.sh`，从 uv 可发现的本地解释器中选择 3.12，优先使用仓库环境，并兼容本机已有的全局 uv Python；不自动下载解释器。未找到时明确提示先安装。需要指定解释器时使用 `UV_PYTHON=/绝对路径/python ./启动桌宠.command`；显式配置不兼容或不存在时直接报错，不静默换用其他版本。宿主由 `uv run --locked boxagent` 启动，`./启动桌宠.command --check-install` 使用已同步的项目环境离线检查。

保留已在使用的 `uv-cache`、记忆环境和运行组件路径，避免迁移破坏现有进程。虚拟环境的激活文件和命令入口含绝对路径；更换仓库位置后应重新安装，不能直接搬运环境。

`启动桌宠.command` 准备并复用 `.runtime/desktop/BoxAgent.app`，为与安装版（`com.boxagent.desktop`）隔离权限，源码运行包使用独立 Bundle ID `com.boxagent.desktop.dev`（显示名 `BoxAgent Dev`）；独立控制台 `pnpm --filter boxagent-panel start` 共用该本机 bundle。它基于依赖内 Electron.app 复制后设置产品身份，默认自动检测本机钥匙串的 `BoxAgent Local Dev` 证书签名（也可通过 `BOXAGENT_SIGN_IDENTITY` 指定），找不到时回退 ad-hoc 签名，源运行时/图标/签名不变则不重复构建，依赖文件不被改写。固定本地证书建法见 [macOS 本地开发包稳定签名指南](macos-local-signing.md)。仍通过启动脚本注入 Python 和产品数据目录；此 bundle 不是独立发行包。

## 桌宠宿主与语音

准备 Xcode Command Line Tools、uv、Node.js、pnpm、PortAudio、pkg-config、Git LFS 与 jq。使用 Homebrew 的机器可执行：

```sh
brew install uv node pnpm portaudio pkg-config git-lfs jq
```

这是系统工具安装；后续 Python、项目依赖、模型和缓存由仓库内安装入口管理。本机验证使用 uv 0.9.13、pnpm 10.33.2；根目录工作区的 `packageManager` 固定为 pnpm 10.33.2。先按下文准备官方 Codex、工具宿主与 Computer Use 组件，再执行安装。

当前支持的完整产品配置要求先在项目根目录完成凭据、运行组件和 3D 资产的准备：

```sh
zsh scripts/set-key.zsh
./scripts/install.sh
```

`install.sh` 可重复执行：准备仓库内 Python，以锁文件同步宿主、视觉和记忆依赖，补齐缺失的 AOQ Framework，校验或下载模型，拉取 Git LFS 资产并构建播放器，安装并构建 React / Electron 伙伴控制台，最后执行安装检查。它不会修改密钥、删除用户数据、自动登录账号或替用户设置系统权限。

只检查安装与配置，不调用云端、不操作应用：

```sh
./scripts/install.sh --check
```

检查覆盖固定依赖版本、模型文件摘要、Framework、播放器、控制台构建与 Electron 可执行文件、运行组件签名与所选决策服务凭据是否存在；不验证密钥有效性、云端连通性、系统权限或可见 UI。缺少项目时返回非零状态。安装和检查通过后启动（Electron 统一桌宠、小窗和控制台）：

```sh
./scripts/run-pet.sh
```

已在这台 Mac 的安装版里准备好模型和用户数据时，开发期间可以直接运行：

```sh
make dev
```

此入口从仓库读取源码和 `.env.local`，复用 `~/Library/Application Support/BoxAgent` 中的会话、微信状态和已下载模型；也可以通过 `BOXAGENT_DATA_DIR` 指定数据目录。不要同时运行安装版，以免抢占麦克风和 Engine。它不制作 DMG、不重新执行 onboarding；Python 改动由源码监听重启后端，前端改动在下次启动时自动构建。缓存的 Electron 宿主仍在 `.runtime/desktop/`，普通 Python、React 和界面脚本修改不改变其签名；不要把该目录当作旧安装包删除。

微信接入仍需要本机开发配置；此脚本不会自动解密首次向导保存的微信凭据。新同事首次接入和带向导源码运行的资源准备，见 [微信接入说明](wechat-onboarding.md#同事从仓库本地运行2026-11-20)。复用数据目录不代表已经启用微信。

本地脚本启动后不再强制弹出阻塞式权限弹窗，你可按需使用，或通过菜单「BoxAgent → 设置与权限…」（`⌘ + ,`）打开「伙伴控制台 → 设置 → 语音与桌面」里的常驻「系统权限（macOS）」卡片检查并逐项申请麦克风、语音识别、屏幕录制和辅助功能权限。检查本身不会弹出授权请求；点击「前往授权」才会申请或跳转系统设置。状态也写入 `<BOXAGENT_DATA_DIR>/logs/local-permissions.json`，不包含凭据或画面。系统设置中的同名条目不代表当前运行进程一定已有授权；录屏／辅助功能变更后可能需要退出，再执行同一个启动脚本。

源码 checkout 默认将 Agent 后端运行在独立 Engine 进程，并监视后端 Python 文件。
后端变更会触发 Engine 重启，Electron 窗口和菜单栏保持不变。正在执行的任务、语音和
审批会被中断；JSONL Product Session、Jev-Mem 长期记忆和本地配置仍可在新 Engine 中恢复。修改原生 UI 或 IPC
客户端时必须重启整个应用。通过 `BOXAGENT_ENGINE_WATCH=0` 可禁用后端源码监听。

配置脚本读取北京地域 DashScope API Key、百炼 Workspace ID、DeepSeek API Key，以及可选的 TypeSafe.ai API Key，写入被 Git 忽略、仅本机可读的 `.env.local`。默认决策服务复用 DashScope Key / Workspace，无需 TypeSafe Key；凭据不应提交到仓库。

外放全双工语音使用 AOQ，由原生 SDK 同时管理麦克风、扬声器、回声消除和降噪。安装：

```sh
./scripts/setup-aoq-sdk.sh
```

`scripts/set-key.zsh` 会同时写入以下配置：

```sh
BOXAGENT_QWEN_TRANSPORT=auto
BOXAGENT_DASHSCOPE_WORKSPACE_ID=<your-workspace-id>
BOXAGENT_DASHSCOPE_REGION=cn-beijing
```

`auto` 会在 Workspace ID 和两个 Framework 都就绪时选择 AOQ。WebSocket fallback 只用于开发诊断，不属于当前正式支持配置；降级原因写入 `<BOXAGENT_DATA_DIR>/logs/runtime/qwen/events.jsonl`。AOQ Token 开发期由 Engine 用 API Key 换取；正式发布应改为业务 AppServer 下发短期 Token，不应将 API Key 放入客户端安装包。

`BOXAGENT_TASK_PROVIDER` 选择的是底层模型 API 来源，不是执行器。设为 `deepseek` 时，
Codex App Server 调用 DeepSeek API；设为 `codex` 时，同一执行器通过 Codex 登录调用 OpenAI。
微信新消息的 Agent 判断、上下文压缩也使用该来源；实时语音与记忆决策使用各自的配置。
启动命令的 `--task-provider` 优先于 `.env.local`，所以修改来源后应重启整个桌宠，
仅重启 Engine 可能继续沿用旧的启动参数。

桌面任务默认要求 `BOXAGENT_TASK_PROVIDER=deepseek` 与 `DEEPSEEK_API_KEY`。Bootstrap 只把密钥以环境变量注入 Codex App Server 子进程；命令行和模型目录不包含真实密钥。Codex 通过仓库内的 DeepSeek 模型目录和 `wire_api="responses"` 调用 `deepseek-flash`，继续复用统一工具循环。

配置完成后，也可以从项目根目录显式启动 DeepSeek 规划路径：

```sh
./scripts/run-deepseek.sh
```

脚本使用同一个启动入口，只检查 `DEEPSEEK_API_KEY` 是否存在；具体密钥由 Python 配置层读取并传给 App Server 子进程。可用 `BOXAGENT_DEEPSEEK_MODEL` 覆盖默认的 `deepseek-flash`，其他参数可直接追加在脚本后。双击 `启动桌宠.command` 与 Codex 项目运行按钮也调用同一入口。

macOS 源码入口会准备 `.runtime/desktop/BoxAgent.app`，再通过 LaunchServices 启动，使系统权限归属 BoxAgent；不需要先制作 DMG。请使用 `./scripts/run-pet.sh`，不要绕过入口直接运行 App 内的二进制。由 IDE 直接拉起进程可能把权限责任归给 IDE；本机曾因此在 IDE 缺少语音识别用途声明时触发 TCC 强制终止。未配置固定证书的临时签名在构建更新后仍可能需要重新授权，开发者可按 [macOS 本地开发包稳定签名指南](macos-local-signing.md) 建一次 `BoxAgent Local Dev` 证书以实现只授权一次。麦克风用于语音，屏幕录制用于本地截图；电脑操作还依赖执行组件获得所需系统权限。产品内的自动／手动授权不是 macOS 权限开关。

## 本地窗口摘要

安装入口通过 `setup-vision.sh` 准备 `.runtime/vision-venv/`，通过 `download-qwen-mlx.zsh` 准备 `.runtime/models/qwen3.5-0.8b-mlx/`。后者校验仓库中固定的 13 个文件摘要，已有匹配文件不会重新下载，新文件在 `.part` 中校验通过后才发布。

下载源仍为 ModelScope 的 master；若上游替换文件，下载将因固定摘要不匹配而失败，不会静默接受新版本。完整的新机器复现仍取决于上游保留对应文件。原始模型来源与推理实验见 [MLX 预实验](qwen-mlx-probe.md)，其中旧路径属于历史记录。

桌宠默认关闭屏幕总结，菜单开启后才启动视觉进程；也可以显式启用：

```sh
./scripts/run-pet.sh --context-interval 15
```

用 `BOXAGENT_PERCEPTION_PYTHON` 与 `BOXAGENT_PERCEPTION_MODEL` 覆盖本机路径。不要把宿主的语音和 macOS 系统依赖装进视觉环境。

#### 可选的 Apple Silicon 视觉加速包

桌面观察、游戏画面和原图问答共用一个 worker。视觉编码和语言预填充使用原有 Qwen 权重。GPU 利用率达到 90% 或读数不可用时，CPU 可以生成候选词，每个输出词都由当前画面的 Metal 目标模型校验。低负载时可使用兼容的 Metal MTP 预测头。缺少候选模型时，worker 使用常规 MLX 解码。

在 Apple Silicon 上，下面的命令从本地 Qwen3.5-0.8B MLX 权重生成 CPU 起草模型。需要 Xcode 命令行工具、llama.cpp b12441 源码、匹配的 macOS ARM64 动态库，以及同型号的 GGUF 文件提供模型和分词器元数据。

```bash
vision_python=.runtime/vision-venv/bin/python
vision_model=.runtime/models/qwen3.5-0.8b-mlx
vision_bundle=.runtime/vision-acceleration
PYTHONPATH="$PWD/src:$LLAMA_SOURCE/gguf-py" "$vision_python" scripts/build_wuwa_cpu_draft.py \
  "$vision_model" "$vision_bundle/text/cpu-draft" \
  --llama-source "$LLAMA_SOURCE" --llama-libs "$LLAMA_LIBS" --gguf-template "$QWEN_GGUF_TEMPLATE"
```

如需 MTP，将本地 Qwen3.5-0.8B MLX 预测头的 `config.json` 和 `model.safetensors` 放入同一包的 `text/mtp/`。在 `.env.local` 设置 `BOXAGENT_WUWA_COREML_BUNDLE=.runtime/vision-acceleration` 后重启。已有加速包可以沿用该环境变量和原路径。

M3 Pro 上已有的 CPU 加速包仍可使用完整词表校验。要启用新的候选词校验，可用本版脚本把 CPU 包构建到新的 `vision_bundle` 目录，切换上述环境变量后重启。

### 《鸣潮》陪玩预览

在 macOS 源码版中设置 `BOXAGENT_GAME_COMPANION=1` 后启动桌宠。点击小窗的「鸣潮」，再把游戏放到前台。预览使用上面的本地视觉环境和屏幕录制权限。切走游戏后暂停采集。

本机已通过桌面安装向导准备模型时，可以让源码版直接使用这份视觉环境。

```sh
BOXAGENT_GAME_COMPANION=1 \
  BOXAGENT_PERCEPTION_PYTHON="$HOME/Library/Application Support/BoxAgent/runtimes/vision/bin/python" \
  BOXAGENT_PERCEPTION_MODEL="$HOME/Library/Application Support/BoxAgent/models/qwen3.5-0.8b-mlx" \
  ./scripts/run-pet.sh
```

陪玩每半秒尝试采一帧，在最近约六秒的画面里判断交手是否已经结束。模型能指出有画面依据的操作时，桌宠才会挑空闲时说一句。实际开始播放后的 20 秒内，你可以追问「哪一下？」。截图由本地模型处理，语音会话使用短评和追问所需的文字。

语音和文字对话也会使用当前通话中仍有效的游戏画面观察。你可以直接说「好吓人」或「刚才跑过去的是什么」，模型会根据对话和画面判断能确认到哪一步。画面观察包含时间范围和所见内容，切走游戏后停止提供新的画面上下文。

进入游戏时，本机 Vision 会读取任务追踪栏。连续两次读到相同的任务目标后，陪玩保存进度，并在语音空闲时问候一次。下次启动游戏读到相同的目标时，问候会提到上次的进度。进度保存在 BoxAgent 数据目录的 `games/wuwa-progress.json`。日志中的 `wuwa.entry.playback` 记录从首次读清任务栏的采样帧到语音开始播放的时间。

### 语音空闲与陪玩告别

普通麦克风会话在约 60 秒没有用户讲话后结束。已有语音播放时先等播完，再断开。用户开始讲话会取消空闲计时，停止讲话后重新计时。聊天小窗按自己的阅读时间和保留条件收起，见 [聊天与陪玩](desktop-displays.md#聊天与陪玩)。

Mac 菜单栏的 BoxAgent 图标直接提供语音和陪玩操作，也可用 `⌃⌥空格` 切换语音。常驻语音唤醒默认关闭，可在菜单中开启「常驻语音唤醒（coco）」。开启后，说 `coco` 即可唤醒。唤醒监听需要持续占用麦克风，蓝牙耳机可能因此在闲置时保持通话模式。关闭常驻唤醒后，仍可在需要交流时通过菜单或快捷键使用耳机麦克风。

陪玩默认关闭。在桌面对话小窗底部点「LoL」或「鸣潮」，同一次操作会连接语音并切换陪玩对象。也可以在语音连接后说「进入英雄联盟陪玩模式」。开启后暂停一分钟空闲断线，关闭陪玩后恢复普通计时。麦克风仍可单独关闭，重启后需重新开启陪玩。

开启时，每轮对话会注入陪玩模式提示，说明当前搭子身份、根据画面接话与情绪互动、使用已确认任务信息查攻略，以及正常处理微信和音乐等临时请求。关闭后不再注入；模式本身不表示识别到了具体游戏，也不提供额外操作授权。

明确说「书书，你先下去吧」「先这样吧」等结束语时，先说完简短告别，再断开语音。告别开始即暂停游戏主动播报，已排队的旧评论也随之取消。游戏内控制条可以关闭麦克风并保留语音输出，也可以单独停止游戏短评。读屏仍由陪玩开关控制，微信和后台任务会继续，临时网络断线会自动重连。

## 电脑操作执行器

当前代码需要一套同时包含 `codex` 和同目录 `codex-code-mode-host` 的运行时，并按以下顺序选择：

1. `BOXAGENT_CODEX_BIN` 显式指定的 `codex`；
2. 项目内 `.runtime/codex-0.153.0/codex`；
3. `${CODEX_HOME:-$HOME/.codex}/plugins/.plugin-appserver/codex-cli/bin/codex`；
4. `PATH` 中的 `codex`；
5. macOS 系统或用户「应用程序」文件夹中的 ChatGPT.app 自带的 App Server。

`make dev` 和双击 `启动桌宠.command` 都会把找到的配对运行时传给桌面引擎。机器上已有完整的一套时，平时可以直接启动。只有使用特殊安装位置时才需要显式配置路径。

如果需要准备项目内的固定版本，可按以下方式操作：

1. 从 [官方 0.153.0 发布页](https://github.com/openai/codex/releases/tag/rust-v0.153.0) 获取 Apple Silicon macOS 的 Codex 和同版本 `codex-code-mode-host` 压缩包。
2. 解压后将两个可执行文件放为 `.runtime/codex-0.153.0/codex`、`.runtime/codex-0.153.0/codex-code-mode-host`，保留执行权限；确认来源和签名，不修改签名或绕过系统校验。
3. 通过官方 Codex 客户端完成登录，并安装其 Computer Use 组件。程序读取 `${CODEX_HOME:-$HOME/.codex}/computer-use/Codex Computer Use.app/Contents/SharedSupport/SkyComputerUseClient.app/Contents/MacOS/SkyComputerUseClient`。

## Jev-Mem Worker

记忆适配层使用独立虚拟环境，不把 Torch、Transformers 和 FAISS 装入桌宠的 PEP 723 环境：

```sh
./scripts/setup-jev-mem.sh
```

Jev-Mem 源码已经随 BoxAgent 固定在 `boxagent/infrastructure/memory/jev_mem/`，不再从 `.runtime/` 克隆或导入源码。独立解释器默认位于 `.runtime/jev-mem-venv/bin/python`，只负责隔离重型依赖；新安装的持久化目录为 `.runtime/pet/memory/jev-mem`。可分别用 `BOXAGENT_JEV_MEM_PYTHON` 和 `BOXAGENT_JEV_MEM_CACHE` 覆盖；已有 `.runtime/pet/memory/jev` 时会继续读取旧 Store，避免升级后看不到已有记忆。

安装版 Onboarding 固定下载 `google/embeddinggemma-2` 的修订版 `f9972ac22e696a105c482202646979e33e4b5a1e`，默认仅保留文本权重（约 552 MB），在 Apple Silicon CPU 上生成 768 维向量。首次下载会临时占用完整模型所需的空间。勾选「保留完整模型权重」会保留约 1.45 GB 的检查点，供后续支持图像或音频检索时使用。当前记忆检索使用文本。已有 MiniLM 模型的安装会回到「本地组件」准备新版模型。

源码模式可从仓库根目录使用同一准备入口。若自定义了 `BOXAGENT_DATA_DIR`，同时调整命令中的 `--data`。需要完整权重时，在命令前设置 `BOXAGENT_EMBEDDING_KEEP_MULTIMODAL=1`。

```sh
PYTHONPATH="$PWD/src" .runtime/jev-mem-venv/bin/python \
  -m boxagent.entrypoints.startup_probe prepare-memory \
  --data "$PWD/.runtime/pet" --model "$PWD/.runtime/pet/models/qwen3.5-0.8b-mlx"
```

运行时会读取该数据目录的 `models/embedding`，也可用 `BOXAGENT_EMBEDDING_MODEL` 指向另一个本地模型。旧索引和内存中的图节点向量会在首次加载时一起重建，原文、节点 ID、边及事实和主题的来源引用保留。准备好完整权重后可继续复用已经生成的文本索引。大型历史的首次加载可能较慢。

真实记忆后端使用 `BOXAGENT_JEV_MEM_BACKEND=jev`。`BOXAGENT_DECISION_PROVIDER=auto` 在配置 DashScope Key / Workspace 时优先阿里云百炼 `decision-model`，否则选择 TypeSafe.ai；可显式设置 `aliyun` 或 `typesafe`，后者需要 `TYPESAFE_API_KEY`。记忆决策与回合前意图估计共用所选服务，分别使用 Worker。意图参考默认开启，最多等待 400 ms，`BOXAGENT_INTENT_REFERENCE=0` 仅关闭意图参考。mock System-One 只验证协议，不代表生产记忆质量。

百炼预览版 `decision-model-preview` 于 2026 年 12 月 14 日停服。产品默认使用正式版，按输入 Token 计费，与语音共用 DashScope Key、Workspace 和地域。安装版 Onboarding 用一条合成文本单独验证决策权限。安装版已保存的预览版配置会迁移到正式版，源码运行若显式设置了预览版，请更新本地 `BOXAGENT_DECISION_MODEL`。

Qwen 冷恢复默认在完成消息累计到 18000 字符时异步生成 Context Checkpoint，单次摘要输入
上限为 32000 字符。可分别用 `BOXAGENT_QWEN_CHECKPOINT_TRIGGER_CHARS` 和
`BOXAGENT_CHECKPOINT_SOURCE_CHARS` 调整；后者不能小于前者。Checkpoint 通过独立的
Codex structured turn 生成，不进入桌面任务 Thread；自动记忆准入则把已落盘的原始
Final User Message 直接交给 Jev-Mem，不再调用 Codex 候选提取器，两者都不阻塞当前回复。

产品数据默认落在 `<BOXAGENT_DATA_DIR>`：新安装的 Session 事件、Checkpoint 与上下文账本合并于
`sessions/<id>/session.v1.jsonl`，任务位于 `sessions/<id>/tasks/<task_id>/`；已有 `conversations/index.json` 的安装需离线迁移才切换布局。Jev-Mem 是长期记忆唯一 Store，图、向量、关键词索引与审计位于
`memory/jev-mem/`；异步投递状态位于 `memory/jobs/ingestion.jsonl`；可重建 User Profile
投影位于 `memory/projections/profile.json`。Job 和 Profile 都不是第二份记忆真相。

桌宠启动时会后台预热记忆 Worker。首次启动仍需加载本地 embedding 模型，可能明显慢于后续请求。Final User Message 一经 Session Store 持久化就创建 durable ingestion job，Jev-Mem 完成是否保存、类型判断、关系构造和索引；Assistant 消息、屏幕摘要、原始音频和未经验证的桌面操作中间状态不会进入自动写入链路。显式“记住”带 `explicit` 标记并强制进入 Jev-Mem，但仍经过本地 Secret Filter。

自动写入由真实决策模型判断准入，包括“？”“可以”等短消息；不使用确认词表或字数规则代替判断。准入、类型或关系判断失败时，不回退到 MAGMA 原文写入；durable job 最多重试 3 次，耗尽后保留失败记录与原始会话历史。显式“记住”跳过准入筛选，但类型与关系仍需成功判断。生产 Worker 的 `auto` 与 `jev` 都需要决策模型密钥，缺少密钥会明确报错；模拟模式仅在显式选择 `mock` 时启用。

User Profile 只应用成功的模型提案；模型缺少配置、请求失败或响应格式错误时不使用正则生成替代画像，已有投影保持不变。自动 job 重试时会复用已写入的同源记忆补做画像，避免重复插入节点；job 完成前也包含画像处理。历史已完成的任务不会自动重做，也不会删除已有节点。

后台会话整合默认开启。会话静默满 60 秒、至少保存了 6 条原话且无待写入任务时，BoxAgent 会用已配置的 DeepSeek 模型从已保存的文字中提取事实与主题，相关请求按 DeepSeek 用量计费。缺少 DeepSeek Key 或抽取失败时，仍可写入和召回原话。用 `BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS` 和 `BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS` 调整门槛。设置 `BOXAGENT_MEMORY_SESSION_CONSOLIDATION=0` 可关闭后台写入，已有事实和主题仍可用于深度召回。设置 `BOXAGENT_JEV_USE_CLAIMS_CARDS=0` 可同时关闭后台抽取和结构化召回。

启动桌宠后，从菜单栏星光图标或桌宠右键菜单打开「伙伴控制台…」，在长期记忆页查看图、列表和节点关系。React / Electron 页面通过本机 `engine.sock` 调用同一个 Worker 的脱敏、限量图快照，不直接读取 `graph.json`。删除使用精确节点 ID，并在控制台确认。旧 AppKit 记忆、Skill、角色管理窗口已移除。

完整安装已包含控制台；单独准备依次执行 `pnpm install --frozen-lockfile`、`pnpm --filter boxagent-panel build`、`pnpm --filter boxagent-panel start`。菜单和 `start` 直接载入构建产物。开发时在根目录用 `pnpm dev` 打开支持 Vite 热更新的控制台，或用 `pnpm dev --desktop` 启动完整桌宠。如设置 `BOXAGENT_DATA_DIR`，控制台与桌宠须使用同一目录。设置 → 界面偏好提供中英文及浅色 / 深色 / 跟随系统。架构与通道详见 [前后端连接](BoxAgent-架构重构方案.md#44-伙伴控制台与前后端连接)。

持久化文件保留在本机，但启用真实后端时，Jev-Mem 会把决策所需的记忆文本和查询发送给所选决策服务（默认阿里云，也可选 TypeSafe.ai）；回忆命中的精简内容进入当前千问 Realtime 会话的 Query 参考包，显式深度召回也可通过 Function Calling 返回。不应将这一路径描述为纯本地处理。

## 旧会话迁移与回滚

先退出桌宠和独立 Engine，再运行：

```sh
uv run --python 3.12 python scripts/migrate_sessions_v1.py --data-dir .runtime/pet
# 回滚时导出迁移后的最新正式历史，切回兼容布局
uv run --python 3.12 python scripts/migrate_sessions_v1.py --data-dir .runtime/pet --rollback
```

自定义数据目录须替换 `--data-dir`。迁移复制并校验，保留源目录；回滚生成 `conversations-unified-rollback/`，不撤销电脑动作、不删除长期记忆。Engine 活跃时拒绝操作。新安装直接使用统一布局，不需要迁移。详情见 [交付与迁移边界](需求/2026-10-12-分支交付与PR验收.md)。

这些二进制与登录信息不随仓库提交。仓库安装入口检查本机组件，官方账号登录与 Computer Use 安装仍需要单独完成；当前依赖已验证的组件组合。版本兼容性历史见 [Computer Use 预实验](python-codex-computer-use.md)。

## 开发检查

`make check` 运行 Python 静态检查与测试、面板和 VRM 的构建及测试。首次准备前端时，在根目录一次安装控制台和 VRM 依赖：

```sh
pnpm install --frozen-lockfile
```

```sh
# 本地替身测试，不调用模型或操作应用。
./scripts/run-pet.sh --check

# 原生测试窗口与合成内容，不调用模型或操作其他应用。
./scripts/run-pet.sh --check-ui

# 真实截取前台窗口并调用本地模型，需屏幕录制权限。
./scripts/run-pet.sh --check-context
```

真实语音／电脑操作验收需单独执行，可能产生模型用量或改变应用状态，详见 [脚本目录说明](../scripts/README.md)。不要把全部实验脚本当作无副作用测试批量运行。
