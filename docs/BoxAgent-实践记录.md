# BoxAgent 实践记录

近期功能和修复见 [功能与修复简记](#功能与修复简记)。每条记录包含背景、问题、决策与做法、效果。

> 历史记录：文中 2D 图集、形象商店及相关路径描述的是当时实现；当前产品已改为仅支持 [3D VRM 形象](vrm.md)。

当前结论：BoxAgent 已形成 macOS 原生桌宠、实时语音、通用桌面操作、本地窗口摘要和 Jev-Mem-first 自动/显式长期记忆的可运行 POC；产品主线进一步收敛为“电脑座舱里的具身个人 Agent”：它常驻、随叫随到、有角色形象和连续互动，能感知宿主电脑状态并在授权边界内行动。它不被限定为娱乐或办公 Agent，而是像车端 NOMI 一样作为用户与整个环境交互的统一人格化入口。近期以 macOS 验证“常驻存在 + 低摩擦召唤 + 环境感知 + 克制主动 + 受控行动 + 关系延续”闭环；Windows 和真实机箱屏适配后置。

| 关注项 | 当前状态 | 证据 |
|---|---|---|
| 电脑座舱具身个人 Agent 定位 | planned | 已以 NOMI 作为产品类比，娱乐和办公是能力域而非产品边界；首先在 macOS 验证互动闭环 |
| 原生桌面 POC | implemented | 已迁移到 `interfaces/`、`application/`、`domain/`、`agent/`、`infrastructure/`、`bootstrap/` 与 `entrypoints/`；旧根级实现已删除 |
| Kratos/DDD 目录重写 | implemented，verified | 无兼容 façade；依赖方向、唯一生产装配点、子进程边界和薄入口已有 AST 门禁；最新全量 197 项测试通过 |
| UI / Engine 进程分离 | implemented，verified | AppKit 宿主通过 Unix Socket 调用独立 Engine；真实子进程冒烟中 Engine PID 已切换而 UI PID 保持不变；异常退出和后端源码变化会触发重启 |
| Codex Runtime 长驻与 Thread 恢复 | implemented，verified | Engine 内应用级 `CodexRuntimeHost` 持有 App Server；Thread 按 Product Session 绑定，真实跨进程恢复保持同一 Thread ID；跨 Runtime 历史已通过 `thread/inject_items` 原生注入 |
| 本地数据底座 | implemented，部分 verified | Conversation 使用自有 JSONL Session Event Log；文字/语音统一 Qwen 入口、Summary Checkpoint、Codex 后台终态与 Notification Outbox 已端到端验证；Session 切换 UI 仍待实现 |
| 本地开发环境 | verified | `.venv-pet/` 宿主环境、`.venv/` MLX 环境、`.runtime/jev-mem-venv` 记忆环境；最新全量自动化测试见本文末尾 |
| DeepSeek Flash 文本与工具调用 | verified | API 返回 `deepseek-flash`，普通对话和标准 `tool_calls` 请求成功 |
| DeepSeek Flash 视觉输入 | verified | 单张合成 PNG 中的红色方块、`BOX 73` 和蓝色圆形均被正确识别；尚未完成真实桌面任务集验证 |
| 无 Codex 模型的 Computer Use 工具桥接 | verified | Codex App Server 未启动模型 turn 时成功发现 9 个 Computer Use 工具；仍依赖本机闭源执行组件 |
| DeepSeek 桌面 Agent | implemented，verified（计算器链路） | DeepSeek 已作为 Codex App Server 的原生 Responses Provider；除三轮连续计算与跨 Engine Thread 恢复外，已从真实桌宠 AppKit 发送按钮经独立 Engine 完成 `314+159=473`，并由独立 Computer Use 读取结果；尚不等于多应用任务集评测 |
| Jev-Mem-first 长期记忆 Phase 4 | implemented，verified | Jev-Mem 是唯一长期 Store；Final User Message durable ingestion、Profile/Narrative、L2 direct/L3 deep、精确删除和旧 Canonical active 记录一次性升级导入已接入；Mock 与真实 JEV Decision backend E2E 均通过 |
| 原生记忆看板 | implemented，verified | AppKit 宿主内嵌本地 `WKWebView + vis-network`，展示 Jev-Mem 脱敏节点、来源和关系；支持筛选、拖动、缩放、平移、聚焦、原生详情联动与确认删除 |
| Skill 管理 | implemented，verified | 内置/用户 Skill Catalog、文件 CRUD、持久启停、Engine IPC、Codex allowlist 投影与原生管理页已完成；深色模式 AppKit 页面已渲染验收 |
| Qwen 前台与完成通知 | implemented，verified | 文字/语音统一进入 Qwen，普通聊天不启动 Codex；后台 DeepSeek/Codex 任务期间可继续聊天，终态进入持久 Outbox 并在真实音频 `playback_started` 后确认送达 |
| Qwen AOQ 回声消除 | implemented，locally verified，live blocked | AOQ 1.3.0 macOS Framework、Token 映射、Data Track、原生音频设备和 WebSocket 降级已接入；SDK 加载/销毁冒烟与 207 项回归通过；真实外放 AEC 验收缺百炼 Workspace ID |
| 动态 Environment Context | implemented，tested | 强类型本机 Provider 每轮只采集当前本地时间、周几和时区；Codex/Qwen 在当前 User Item 前注入动态 Evidence |
| 责任驱动的主动性 | planned | 当前只有一次性后台任务和周期性窗口摘要；没有持久责任、变化检测、通知预算、跨会话恢复或分级授权 |
| 开源发布准备 | blocked | 安装仍依赖本机 Codex Computer Use 组件，克隆仓库后不能只靠公开依赖完整运行 |

## 2026-10-07：Qwen Realtime 迁移到 AOQ 优先传输

### 目标与边界

原 WebSocket 链路由 BoxAgent 自行采集麦克风并播放模型音频，外放时模型的声音会重新进入麦克风，导致 Agent 把自己的回复当成用户插话并打断自己。本轮将 macOS 主链改为 AOQ 优先：AOQ SDK 管理原生麦克风、扬声器、AEC 和降噪；Qwen 的 JSON 事件改走 Data Track。Product Session、Context Checkpoint、Jev-Mem、Function Calling、Skill 和 Notification Outbox 协议不变。

### 实现

- 新增 `AoqTokenClient`，按官方 `/{WorkspaceId}.{region}.maas.aliyuncs.com/api/v1/webrtc/realtime`
  路径用 API Key 换取短期 `sid / aoqTokenForClient / relay / fingerprint`；不完整响应会在进入原生 SDK 前失败。
- 通过 PyObjC 动态加载 `AoqClientSdk.framework` 和 `PluginOpus.framework`；固定
  Opus 48 kHz mono、Audio + Data 双向 Track，启动 SDK 内置采集和播放。
- 保留现有 `QwenRealtimeSession` 的事件处理；AOQ 只替换传输和音频边界。用户真实说话仍由
  `input_audio_buffer.speech_started` 触发 barge-in，此时原生 `interruptAudioPlayer` 立即清除下行播放，不取消后台任务。
- `BOXAGENT_QWEN_TRANSPORT=auto` 在 Workspace ID 或 Framework 缺失时保留 WebSocket 降级，并把选择与原因记到
  `runtime/qwen/events.jsonl`。可用 `websocket` 显式固定旧链路。
- `scripts/setup-aoq-sdk.sh` 固定 AOQ 1.3.0 的官方 URL 与 SHA256，二进制只落到忽略的
  `.runtime/aoq-sdk/1.3.0/`，不进入 Git。

### 验证证据

SDK 安装脚本在隔离目录完整下载、校验和解压，得到：

```text
AoqClientSdk.framework.zip  sha256=44c757f0c88c6aeeae725f60aa0ef8ce5bce1621a1f514a93e2f2df3b3b1ba55
PluginOpus.framework.zip    sha256=fd1b7f92ae40dd8bb6b1df1adb808b9f52af1ff08458f0189df5ab1fef9f1dbb
AoqClientSdk architectures: x86_64 arm64
PluginOpus architectures:   x86_64 arm64
```

PyObjC 使用真实 Framework 创建 Engine，对无效本地 Relay 发起异步连接后完成销毁：

```text
create_and_connect_returned=True
sdk_version=1.3.0.58585095
callback_types=['_aoq.connection']
destroyed=True
```

确定性测试覆盖 Token 响应映射、缺字段拒绝、SDK/Workspace 降级、Data Track、原生 barge-in、音频 delta 不回灌旧播放器、媒体/Data Track 乱序时的通知送达回执与 Factory 选路：

```bash
.venv-pet/bin/python -m pytest -q
```

```text
207 passed in 5.39s
```

当前 `.env.local` 已有 DashScope Key，但没有 `BOXAGENT_DASHSCOPE_WORKSPACE_ID`，因此真实外放下的“Agent 不再听到自己、用户插话仍可打断、字幕/工具/任务通知不回归”仍为 `blocked`，不得从本地 Framework 冒烟推导为真实 AEC 已验收。开发阶段 Engine 仍会使用 API Key 换取 Token；正式发布必须改为业务 AppServer 下发短期 Token。
当前运行中 Engine 已按预期写入：

```json
{"event":"transport.fallback","requested":"auto","selected":"websocket","reason":"未配置 BOXAGENT_DASHSCOPE_WORKSPACE_ID"}
```

降级链路随后暴露了 DashScope 空闲关闭文案变体：旧过滤只识别
`no user input was received for 180 seconds`，新响应为
`response_idle_timeout / no response was generated for 180 seconds`，导致 WebSocket 1007 关闭帧被当作产品错误显示。现在 Provider error event 和随后的 `ConnectionClosed` 异常共用同一组语义判定；文字会话下次输入时重连，麦克风会话回到 off 状态，不再把正常空闲生命周期暴露给用户。

本轮没有 commit、push、分享或修改远程权限。

## 2026-10-07：完成 Jev-Mem-first Phase 4 迁移与命名收敛

### 目标与前态

把长期记忆从“Codex 每轮候选提取 → Canonical Ledger → Jev-Mem 派生索引”收敛为“Final User Message → durable Job → Jev-Mem admission/store”，并将 Jev-Mem 全部生产能力纳入 BoxAgent 仓库和版本边界。Profile 与 Narrative 作为可重建投影，不再新增独立通用 Fact Store。同时明确命名边界：`Jev-Mem` 是长期记忆系统，`JEV Decision Model` 是 TypeSafe.ai 提供的外部决策后端。

### 实现前基线

```bash
.venv-pet/bin/python -m pytest -q
```

```text
181 passed in 7.11s
```

### Jev-Mem 能力审计

当前上游源码位于开发期 `.runtime/jev-mem-src`，约 6.5 MB、162 个文件。确认需要迁移并保持回归覆盖的运行能力包括：

- admission 及 episodic/semantic/procedural/preference 类型判断；
- semantic/temporal/causal/entity 图关系；
- vector + keyword + RRF anchors、graph routing、budget、multi-hop、evidence sufficiency 与 stopping；
- Episode/Narrative/Session、consolidation、temporal parser、answer formatter；
- Jev、Laya、Laya-MLX backend；
- cache、audit、fallback、FAISS/Numpy vector backend 与 persistence。

Jev-Mem 当前原生节点为 `EVENT / EPISODE / NARRATIVE / ENTITY / SESSION`，不存在独立 `FACT` Node。因此 BoxAgent 保存完整 Observation，Profile 由 DeepSeek Flash 生成受限 JSON Patch，Narrative 从完备 Context Checkpoint 生成。

### 完成状态

生产主链已经收敛为：

```text
Final User Message commit
→ durable Memory Ingestion Job
→ Secret Filter
→ Jev-Mem admission/type/store
→ Profile projection

Context Checkpoint → Jev-Mem Narrative
L2 → raw query + direct retrieval
L3 → Agent query + deep retrieval
```

完成的代码收敛包括：

- Jev-Mem 源码现位于 `boxagent/infrastructure/memory/jev_mem/`，Worker 不再依赖 `.runtime/jev-mem-src`；
- 删除 Canonical Ledger、Codex Candidate Extractor、旧 `memory_extraction.py` 及审批/拒绝/索引重试 API；
- `MemoryModule` 成为 Conversation、Harness、Qwen、Codex、Engine IPC 与 UI 的唯一长期记忆边界；
- Profile 与 Narrative 作为 Jev-Mem 上的可重建投影，Narrative 可被 direct/deep retrieval 召回；
- 旧 `memory/extraction/jobs.jsonl` 可一次性迁入新 Job Store；旧 `memory/ledger/snapshot.json` 的 active 记录由后台 importer 导入 Jev-Mem，已有 backend link 不重复写入，deleted/superseded/pending 记录不会复活；
- 记忆看板改为 Jev-Mem 原生脱敏节点，不再伪装 Canonical revision/status。

### 验证证据

确定性回归：

```bash
.venv/bin/python -m pytest -q
```

```text
172 passed in 8.74s
```

Mock 与真实 JEV Decision backend 使用同一 Jev-Mem E2E 脚本：

```bash
.venv/bin/python scripts/check_memory_e2e.py --backend mock
.venv/bin/python scripts/check_memory_e2e.py --backend jev
```

两种后端均返回：

```text
user_commit_to_jev=passed
legacy_canonical_upgrade=passed
cross_session_l2_recall=passed
narrative_recall=passed
secret_rejection=passed
delete_no_resurrection=passed
```

真实 JEV Decision backend 运行的最终 `health.status=ready`、`backend.backend=jev`，Job 状态为
`completed=1`。这证明真实 admission、跨 Session L2、Narrative、Secret 拒绝和删除不复活
贯穿同一生产 API；单次 E2E 仍不能替代 LoCoMo/LongMemEval 全量质量回归或长期漂移评测。

静态验证：

```bash
.venv/bin/python -m compileall -q boxagent scripts tests
git diff --check
```

两条命令均以退出码 0 完成。本轮没有 commit、push、分享或修改远端权限。

### Jev-Mem 命名收敛和入口复验

产品内的长期记忆系统统一命名为 `Jev-Mem`；仅在表示 TypeSafe.ai 的外部决策服务时使用 `JEV Decision Model`。Python 包名使用合法标识符 `jev_mem`，生产环境变量使用 `BOXAGENT_JEV_MEM_*`；旧 `BOXAGENT_JEV_MEMORY_*` 只作为升级过渡别名，避免已有安装突然失效。命令入口同步更名为 `scripts/jev_mem_worker.py` 和 `scripts/setup-jev-mem.sh`。

首次直接用记忆 Worker 虚拟环境启动完整 E2E 失败：宿主应用导入 Qwen Runtime 时缺少 `websockets`。这说明 `.runtime/jev-mem-venv` 只是子进程依赖边界，不能代替宿主 `.venv-pet`。改用宿主环境后执行：

```bash
.venv-pet/bin/python scripts/check_memory_e2e.py --backend mock
.runtime/jev-mem-venv/bin/python scripts/jev_mem_worker.py --help
.venv-pet/bin/python -m pytest -q
.venv-pet/bin/python -m compileall -q boxagent scripts tests
git diff --check
```

结果：Jev-Mem E2E 的 `legacy_canonical_upgrade`、`user_commit_to_jev`、`cross_session_l2_recall`、`narrative_recall`、`secret_rejection` 和 `delete_no_resurrection` 全部为 `passed`；Worker 新入口能正常显示 CLI 协议；最终文件状态下的全量测试为 `180 passed in 5.07s`，静态编译与 diff 检查均通过。本次复验使用 mock JEV Decision backend，证明改名后的本地子进程、持久化和上层调用链未断裂；本次未重复消耗真实 TypeSafe.ai 服务。

仓库内置 Jev-Mem 的离线 demo 也通过：写入 4 条 Observation，完成 vector/keyword/graph 检索、
预算分配、多跳停止判断，`latency_seconds=0.0295`，最终
`stopping_decision=evidence_sufficient`。`python -m boxagent.infrastructure.memory.jev_mem.api --help`
能够列出 build/query/test、Jev-Mem config、mock 和 read/write 开关。该证据确认 vendored API 可运行，
但没有在本轮下载并跑完整 LoCoMo/LongMemEval 数据集。

### 尚未完成的质量增强

- 自动 supersede/conflict/merge/promote 与敏感内容 review；
- Episode/Project 级多尺度 Narrative consolidation；
- Profile delta 的活跃连接增量注入；
- LoCoMo/LongMemEval 全量回归、中文陪伴质量集与延迟分位数；
- 导出、清空、来源解释等完整记忆管理产品能力。

这些是 Jev-Mem-first 主链之上的质量和产品增强，不再引入第二套长期记忆 Store。

> 注：下文 2026-10-06 的 Canonical Ledger、Codex Candidate Extractor、审批与索引重试记录是当时真实执行过的历史证据，现已被本节架构取代；保留它们用于解释设计为何收敛，不代表当前生产路径。

## 资源

- [OpenAI Dots 官方文档](https://learn.chatgpt.com/docs/dots)
- [a16z personal agent 对话的中文评述：这才是 personal agent 的正确打开方式](https://mp.weixin.qq.com/s/M2gamEfyNq-H_zzcQDvH6w)
- [Meta Muse 官方介绍](https://ai.meta.com/muse/)
- [Instinct 官方介绍](https://instinct.com/)
- [OpenClaw](https://github.com/openclaw/openclaw)
- [Browser Use](https://github.com/browser-use/browser-use)
- [Letta](https://github.com/letta-ai/letta)
- [LangGraph](https://github.com/langchain-ai/langgraph)
- [AutoGen](https://github.com/microsoft/autogen)
- [CrewAI](https://github.com/crewAIInc/crewAI)
- [AIRI](https://github.com/moeru-ai/airi)
- [OpenVoiceOS](https://github.com/OpenVoiceOS/ovos-core)
- [COVESA Vehicle Signal Specification](https://github.com/COVESA/vehicle_signal_specification)
- [Eclipse KUKSA Databroker](https://github.com/eclipse-kuksa/kuksa-databroker)
- [Eclipse Velocitas](https://eclipse.dev/velocitas/)
- [Android Automotive OS](https://source.android.com/docs/automotive/start/what_automotive)
- [Automotive Grade Linux](https://www.automotivelinux.org/)

## 2026-09-19：核对当前 POC 架构

### 目标与前态

确认仓库的实际架构边界，避免把历史规划中的专注委托、长期记忆和时间线误写成已实现能力。

### 操作

1. 阅读入口、Runtime、语音、执行器、桌面宿主、本地视觉 worker 和测试代码。
2. 对照 `README.md`、`docs/poc-implementation.md` 与实际调用链。
3. 运行仓库提供的本地替身测试。

### 证据

```text
Ran 33 tests in 0.727s
OK
```

当前调用关系：

```mermaid
flowchart LR
    U[用户] --> D[AppKit Desktop]
    D --> R[Runtime + Snapshot]
    R --> V[Qwen 实时语音]
    R --> E[桌面任务执行器]
    R --> C[本地窗口摘要]
    E --> CU[Computer Use]
    CU --> A[macOS 应用]
    C --> M[本地 MLX Qwen3.5-0.8B]
    R --> D
```

### 解释与结论

当前系统是三条能力通路在 `Runtime + Snapshot` 汇合的单 Agent POC，而不是多 Agent、长期记忆或持久工作流系统。

### 下一步

在新增主动任务前先抽象模型规划与桌面工具传输接口，避免继续扩大 `Runtime` 和 `CodexExecutor` 的职责。

## 2026-09-30：恢复可复现的本地环境

### 目标与前态

首次执行 `uv run --script scripts/pet.py --check` 时，PyAudio 因缺少 `portaudio.h` 无法构建，本地 MLX 环境和模型目录也不存在。

### 操作

```bash
brew install portaudio
uv venv .venv-pet --python 3.12
uv pip install --python .venv-pet/bin/python \
  'pyaudio>=0.2.14' 'websockets>=15,<17' \
  'pyobjc-framework-Cocoa>=11,<13' \
  'pyobjc-framework-Quartz>=11,<13' 'pillow>=11,<13'

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python \
  'mlx-vlm==0.7.0' 'mlx==0.32.2' 'mlx-metal==0.32.2' requests jinja2
zsh scripts/download-qwen-mlx.zsh
uv run --script scripts/pet.py --check
```

### 证据

```text
宿主依赖导入成功
mlx-vlm 0.7.0
mlx 0.32.2
mlx-metal 0.32.2
模型文件逐项 SHA-256 校验通过
window_summary_worker: {"ready": true}
Ran 33 tests in 0.727s — OK
```

### 解释与结论

宿主和本地视觉的 Python 依赖已经可复现，但系统级权限、语音服务和真实桌面操作仍需单独验收。

### 下一步

增加一条不操作真实应用的启动前诊断，集中检查 PortAudio、模型、密钥、Computer Use 路径和 macOS 权限提示。

## 2026-09-30：验证 DeepSeek Flash 作为桌面规划模型

### 目标与前态

判断 `deepseek-flash` 能否替代 Codex 原生模型承担规划、视觉理解和工具调用，而不是只依赖模型名称或产品说明作结论。

### 操作

1. 调用 `/models` 验证当前账户可用模型。
2. 发送普通中文对话请求。
3. 提供一个 `desktop_get_app_state` 工具定义，验证 Function Calling。
4. 发送包含红色方块、文字 `BOX 73` 和蓝色圆形的合成 PNG，验证视觉理解。
5. 启动 Codex App Server 但不创建模型 turn，只建立线程并列出 Computer Use 工具。

### 证据

| 检查 | 结果 | 边界 |
|---|---|---|
| 模型发现 | `deepseek-flash` 可用 | 只代表当前账户和当前日期 |
| 普通对话 | HTTP 200，中文回答正确 | 单请求冒烟测试 |
| Function Calling | `finish_reason=tool_calls`，参数符合 schema | 尚未运行完整多步任务循环 |
| 视觉输入 | 正确识别两个图形及文字 | 合成图单样本，不代表真实 GUI 稳定性 |
| Computer Use 工具桥接 | 未运行 Codex 模型 turn，发现 9 个工具 | 仍使用 Codex App Server 和本机 Computer Use 组件 |

### 解释与结论

将“模型规划器”和“桌面工具传输”拆分后，DeepSeek Flash 在协议能力上可以承担规划和视觉推理，但是否能替代现有 Codex Agent 必须由配对桌面任务评测决定。

目标结构：

```mermaid
flowchart LR
    R[Runtime] --> L[通用 Agent Loop]
    L --> P[DeepSeek Flash Planner]
    P -->|tool_calls| L
    L --> T[ComputerUseTransport]
    T -->|AX 文本 + 截图| L
    T --> B[Codex App Server Bridge]
    B --> C[Computer Use MCP]
    C --> A[macOS 应用]
```

### 下一步

实现最小 `DeepSeekExecutor`，在同一套工具、提示词、预算和任务初态下，与当前执行器完成至少 10 个配对任务的 go/no-go 验证。

## 2026-09-30：对标个人助理 Agent 市场

### 目标与前态

确定 BoxAgent 应解决的产品问题和开源差异，而不是把通用多 Agent 编排包装成个人助理。

### 操作

1. 阅读 OpenAI Dots、Meta Muse 和 Instinct 的官方产品说明。
2. 阅读 OpenClaw 的 README 与 Gateway 架构说明。
3. 通过 GitHub API 获取相关开源项目的公开指标快照。

### 证据

闭源产品共同强调的能力：

| 产品 | 持续工作 | 主动跟进 | 电脑/浏览器 | 跨渠道 | 记忆 | 审批/接管 |
|---|---:|---:|---:|---:|---:|---:|
| OpenAI Dots | 是 | 是 | 云端与本机 | ChatGPT、电话、Slack、Teams | 是 | 是 |
| Meta Muse | 是 | 是 | 共享安全电脑与浏览器、本机应用 | Muse App、Mac、WhatsApp | 是 | 是 |
| Instinct | 是 | 是 | 手机与电脑 | 短信与电话 | 是 | 官方首页未完整说明 |

GitHub 指标为 2026-09-30 查询快照，不代表质量或长期趋势：

| 项目 | 定位 | Stars |
|---|---|---:|
| OpenClaw | 本地优先、多渠道个人助理 | 390,819 |
| Browser Use | 浏览器操作组件 | 116,770 |
| OpenHands | 软件开发 Agent | 89,576 |
| Open Interpreter | 本地执行/编码 Agent | 68,478 |
| AutoGen | 多 Agent 编程框架 | 61,230 |
| CrewAI | 角色式多 Agent 编排 | 59,207 |
| OpenManus | 通用 Agent | 58,442 |
| LangGraph | 有状态 Agent 编排 | 42,497 |
| Letta | 有状态记忆 Agent 平台 | 24,981 |
| Agent Zero | 通用 Agent 框架 | 19,354 |
| Leon | 开源个人助理 | 17,548 |

### 解释与结论

开源市场已经有成熟的多渠道助理和通用 Agent，BoxAgent 更可辩护的切口是“本机具身、可观察、可审计、可替换模型的桌面个人 Agent”，而不是再次实现一套泛化的多 Agent DAG。

### 下一步

用一页产品契约固定核心用户、三个高频责任、明确不做项和可量化验收，再决定是否进入持久任务与长期记忆开发。

## 2026-09-30：形成候选产品路线

### 目标与前态

把市场对标转换为能够产生代码、评测、演示和简历证据的阶段计划。

### 操作

候选定位：**BoxAgent 是运行在个人电脑上的可见桌面伙伴，能够持续跟进用户交给它的责任，并为每次操作提供证据、审批和可撤销边界。**

建议先聚焦三个责任：

1. 根据用户目标跨应用完成一次性桌面任务，并引用最终状态证据。
2. 持续观察一个明确责任，在发生重要变化时主动提醒，而不是固定频率刷状态。
3. 保留用户明确授权的偏好、决定和未完成事项，并允许查看、修正和删除。

六周候选里程碑：

| 周期 | 交付物 | Go/No-go 证据 |
|---|---|---|
| 第 1 周 | `Planner`、`ToolTransport`、`DeepSeekExecutor` 接口拆分 | 现有 33 个测试不回归；DeepSeek 完成 10 个配对任务 |
| 第 2 周 | 开放的 macOS Accessibility + 截图执行后端 | 不安装 Codex Computer Use 也能完成至少 3 类应用操作 |
| 第 3 周 | SQLite 持久任务、唤醒条件和恢复机制 | 进程重启后任务不丢失；重复唤醒不重复执行副作用 |
| 第 4 周 | 有来源、作用域和过期时间的用户记忆 | 可查看、修改、删除；冲突时不静默覆盖 |
| 第 5 周 | `PersonalAgentBench` 与基线 | 同初态比较成功率、安全违规、人工接管、延迟和成本 |
| 第 6 周 | 一键安装、演示视频、公开路线图与首个 release | 新机器按文档可启动；发布材料不依赖私人二进制或密钥 |

### 解释与结论

简历价值应来自“开放执行后端、持久责任模型、安全边界和可复现实验”的组合，而不是 Agent 数量、状态数量或未经消融的复杂机制。

### 下一步

先完成第 1 周的配对任务 PoC；如果 DeepSeek 相比现有基线的任务成功率下降超过 10 个百分点，或出现未授权高风险动作，则暂停替换并优先修复工具回传和审批策略。

## 2026-09-30：将“主动性”收敛为责任驱动的可控闭环

### 目标与前态

根据用户提供的 personal agent 文章，判断主动性对 BoxAgent 意味着什么，并避免把“定时运行一次 LLM”误当成主动 Agent。当前 `Runtime` 只接收用户发起的单次任务；`WindowSummary` 虽然每 15 秒观察前台窗口，但只产生摘要，不会建立责任、判断变化或派发动作。

### 资料观察

微信文章是对 a16z 对话的中文评述，不是原始访谈逐字稿。其中与本项目有关的主张是：

1. 用户更容易感知“省钱、避免损失、免掉麻烦”，而不是抽象的效率提升。
2. 主动性的价值来自发现用户没有显式提出的机会或风险，但一次越界就可能消耗全部信任。
3. 低打扰的 invisible agent 比频繁说话、频繁展示存在感更接近个人助理。
4. 自主权应当随信任累积逐步扩大，而不是默认获得广泛权限。

OpenAI Dots 官方文档提供了可直接核对的产品例子：Dot 会跨对话跟踪进度、根据变化决定何时唤醒，并让用户指定哪些变化值得打扰；会影响账户或共享信息的动作需要审批或交还用户。这支持“责任 + 变化 + 判断 + 权限”的实现模型，但官方文档没有公开其内部调度算法。

### 阶段性答案

BoxAgent 的主动性应定义为：

> 在用户授权的持续责任中，感知与目标相关的变化，只在预期价值高于打扰和行动风险时介入，并保留可审计证据。

一个主动任务不应只保存 prompt，而应保存一份 `ResponsibilityContract`：

| 字段 | 作用 | 例子 |
|---|---|---|
| `objective` | 长期希望维持的状态 | 保证 BoxAgent 的主分支 CI 可用 |
| `sources` | 允许观察的数据源 | GitHub Actions、本地日志 |
| `triggers` | 值得重新评估的事件 | CI 失败、新 issue、截止时间接近 |
| `attention_policy` | 什么变化值得打扰 | 连续失败两次或发布被阻断 |
| `action_policy` | 可自动、需审批、禁止的动作 | 读日志=自动，修改代码=草稿，push=审批 |
| `budget` | 时间、Token、金额和通知上限 | 每日最多两次模型评估 |
| `expiry` | 自动停止时间 | 本次 release 完成后终止 |
| `success_evidence` | 判定任务真正完成的证据 | CI 变绿的 run URL 与 commit SHA |

建议闭环：

```mermaid
flowchart LR
    R[持续责任] --> W[低成本 Watcher]
    W --> D{是否有意义变化}
    D -->|否| Q[静默记录]
    D -->|是| J[价值、置信度、风险、打扰成本]
    J -->|observe| Q
    J -->|notify| N[带证据提醒]
    J -->|draft| F[生成可审阅草稿]
    J -->|ask| A[请求审批]
    J -->|act| X[执行可逆低风险动作]
    A --> X
    X --> V[验证最终状态]
    V --> R
```

不建议让大模型持续读取整个桌面并自由决定做什么。更可控的实现是两级观察：先用廉价的确定性 watcher 检查时间、文件、窗口、日历或 API 的差量，只有命中变化后才调用模型做语义判断。

行动权限初期分为四级：

| 级别 | 行为 | 默认策略 |
|---|---|---|
| L0 Observe | 读取、比较、记录 | 可自动 |
| L1 Notify/Draft | 提醒、整理、起草 | 可自动，但受通知预算限制 |
| L2 Reversible Action | 可撤销的本地变更 | 按责任单独授权，默认先审批 |
| L3 Consequential Action | 发送、购买、删除、发布、涉及账户的动作 | 每次明确审批 |

### 建议的最小演示

第一个主动场景不建议直接做支付、报销或机票退差价；这些价值高，但外部账户、网站反自动化和资金风险会掩盖核心机制。

更适合当前仓库的 MVP 是“守护一个本地长任务”：

> 在本次发布期间关注 BoxAgent 测试和运行日志。平时不打扰；新测试失败、连续两次执行失败或密钥疑似泄漏时通知；可以自动读取日志和生成修复建议，修改代码前询问，不得自动提交或推送。

这个演示能同时验证持久任务、变化检测、低打扰、审批、证据和重启恢复，不需要先接入金融系统。

### 下一步

1. 在写调度器之前，先定义 `ResponsibilityContract`、`Observation`、`Decision`和 `ActionRecord` 四个数据契约。
2. 用 SQLite 保存责任、最后观察状态和通知去重键，进程重启后继续。
3. 先实现确定性 watcher 与规则策略，再把 DeepSeek Flash 放在“有意义变化的语义判断”上。
4. 为主动性增加四个独立指标：有用发现率、无效打扰率、越权动作数、从变化到处置的延迟。

## 2026-09-30：校正为机箱小屏中的娱乐型具身伙伴

### 目标与前态

用户明确最终形态是在电脑机箱上安装小屏，屏幕中常驻 BoxAgent 角色；它首先是娱乐型个人伙伴，未来可扩展到全场景，但不是纯软件办公 Agent。因此，上一节的“项目守护”可作为验证持久任务的工程样例，但不再作为产品首个 Hero Scenario。

### 阶段性产品定位

> BoxAgent 是住在机箱屏幕里的 AI 伙伴：它能感知电脑、游戏、媒体与用户状态，用角色表现和语音低打扰地陪伴，在有价值的时刻主动提醒或帮忙。

产品应当同时保留两种看似相反的特性：

- **角色可见**：机箱屏上始终有表情、动作和状态，建立长期陪伴感。
- **工作隐形**：不要频繁弹窗或聊天，只在新奇、重要或真正有帮助的时刻介入。

### 场景分层

| 层级 | 场景 | 例子 |
|---|---|---|
| S0 氛围陪伴 | 屏幕角色根据时间、音乐、负载和应用状态反应 | 听音乐时跟随节奏；GPU 负载高时表现出“忙碌” |
| S1 娱乐助手 | 理解游戏、音乐、视频与直播上下文 | 游戏启动后切换主题；下载完成后提醒；快捷播放喜欢的歌单 |
| S2 主动伙伴 | 根据持续上下文选择时机 | 连续游戏过久后轻量提醒；更新完成时主动告知；相同错误重复发生时帮助诊断 |
| S3 通用个人助理 | 经授权操作电脑与外部服务 | 打开应用、搜索内容、整理信息、设置提醒 |

第一版应聚焦 S0 + S1 + 少量 S2，而不是先覆盖 S3 的办公工作流。

### 建议的 Hero Scenario

> 用户打开电脑并启动游戏后，机箱屏中的 BoxAgent 自动进入对应角色状态，感知当前游戏、媒体播放、下载进度与主机健康。它平时只用表情和动作陪伴；只在游戏更新完成、设备过热、长时间游戏或用户召唤时开口，并可帮助播放音乐、调整音量、打开游戏或执行明确授权的快捷操作。

这个场景的核心价值不是“节省多少办公时间”，而是：

1. 机箱不再是静态硬件，而是拥有性格和反应的存在。
2. AI 能理解用户正在娱乐的上下文，而不是只等待命令。
3. 主动互动是稀缺且有意义的，不会变成桌面广告或通知噪声。

### 对技术路线的影响

当前 AppKit + MLX 实现默认 macOS，而“机箱小屏”更可能对应 Windows 游戏主机。如果目标硬件确认为 Windows PC，则当前原生界面和 MLX 本地模型不能直接作为发行架构，需要将系统拆分为：

```mermaid
flowchart LR
    E[游戏/音乐/系统事件] --> C[Agent Core]
    V[语音与用户输入] --> C
    C --> P[陪伴与主动决策]
    P --> R[跨平台角色 Renderer]
    P --> T[电脑工具与媒体控制]
    R --> S[机箱小屏]
```

`Agent Core` 保留 Python、模型接口、事件和状态管理；角色 Renderer 需改为能在指定显示器全屏运行的跨平台实现；桌面操作后端则按宿主系统选择 macOS Accessibility 或 Windows UI Automation。

### 下一步

在正式编写 PRD 和技术选型前，需确认目标宿主是否为 Windows 游戏 PC，小屏的连接方式、分辨率、是否触控，以及麦克风和扬声器所在位置。这些选择会直接决定 Renderer、权限、打包和本地模型方案。

## 2026-09-30：确定 macOS-first 产品验证策略

### 决策

用户明确暂不处理 Windows 和真实机箱小屏适配，先在 macOS 上验证产品。因此上一节“需先确认宿主系统后才能继续”的结论已被此决策取代；硬件参数仍会影响最终产品，但不再阻塞近期开发。

### macOS 验证范围

1. 把现有桌宠视为机箱小屏的交互代理，先验证角色状态、视线反馈、主动时机和语音交互。
2. 首批上下文信号限定为前台应用、音乐播放、用户空闲/返回、会话时长和主机健康；不以持续上传整屏截图作为默认感知方式。
3. 首批动作限定为角色表现、语音/气泡提醒、播放控制、音量控制、打开应用和用户明确委托的桌面任务。
4. 开发期保留窗口化桌宠；当需要模拟小屏时，再增加指定显示器或固定视口模式，不先重写 Renderer。

### 产品验证优先级

| 优先级 | 要回答的问题 |
|---|---|
| P0 | 用户是否愿意让这个角色长时间待在屏幕上？ |
| P0 | 它能否根据娱乐上下文做出可感知、但不打扰的反应？ |
| P0 | 它的主动介入是否真正有用，而不是纯随机对话？ |
| P1 | 用户是否会自然地用语音要求它控制媒体或打开应用？ |
| P1 | 角色陪伴是否能转化为持续使用，而不是只有首次新鲜感？ |

### 下一步

基于 macOS 当前能力编写一页娱乐型 PRD，固定一条 10 分钟内可完整演示的 Hero Journey，然后才确定需要增加的事件感知接口和角色动画状态。

## 2026-09-30：复核既有产品定义与 MVP 假设

### 资料中的核心判断

用户提供的既有产品材料将市场缺口归纳为：纯软件 Companion 有对话但缺少实体存在，已有硬件 Companion 有存在但 AI、记忆和主动性弱，带屏机箱则只展示指标或 GIF，没有人格与行动能力。候选机会是将 `Companion → Agent → Hardware` 组合为“住在电脑里的数字生命”。

材料提出的购买驱动顺序是：

1. 视觉效果负责首次吸引。
2. 高频 PC/机箱控制负责日常价值。
3. 长期记忆和陪伴负责长期差异化。
4. 主动性是未来能力，但需单独验证打扰边界。

这些是待访谈和行为实验验证的产品假设，不是已证实的用户需求。

### 与当前实现的对照

| 产品支柱 | 当前状态 | 首个 macOS 版本的差距 |
|---|---|---|
| 角色视觉 | implemented | 已有 2D 桌宠和多状态动画，但尚未验证视觉风格对目标用户的吸引力，也不是 3D 数字人 |
| 语音交互 | verified | 已能实时对话和委托任务；需将语音反馈与角色表情和娱乐动作结合 |
| 电脑操作 | verified POC | 已能通用操作应用，但开源发行仍依赖私有 Computer Use 组件，且没有娱乐快捷动作契约 |
| 环境感知 | implemented POC | 已有前台窗口摘要，但缺少应用启停、媒体状态、空闲/返回和会话时长等低成本事件 |
| 主动性 | planned | 缺少触发事件、打扰策略、冷却去重和 JEV 置信度路由 |
| 长期陪伴 | planned | 没有偏好、作息、常用娱乐应用和角色关系的持久化模型 |

### 第一步不应是单点功能

只做 3D 角色无法验证 Agent 价值，只做 PC 操作又会变成语音快捷指令工具。第一步应实现一个细而完整的“角色 - 语音 - 真实动作 - 状态反馈”闭环：

> 用户说“进入游戏模式”；BoxAgent 立即用动画和语音确认，在 macOS 上打开指定游戏或 Steam、将音量调整到用户配置、播放指定歌单，并把角色切换到娱乐状态；执行结果由真实应用和媒体状态确认。

它同时验证：

- 角色是否有吸引力和存在感；
- 用户是否愿意通过语音对它下达娱乐目标；
- Agent 是否真正改变了电脑状态；
- 角色动画是否与观察、思考、执行和完成一致；
- 用户是否把它视为工具、助手还是伙伴。

### 首个垂直切片

| 模块 | 首版范围 |
|---|---|
| Avatar | 复用当前 2D 形象，补齐娱乐、庆祝、担心、睡眠等状态；同时保留未来 Live2D/VRM 适配边界 |
| Voice | 复用实时语音，将首次听见的确认反馈与慢操作分离 |
| Entertainment Context | 新增应用启停、媒体播放、空闲/返回和游戏会话时长事件 |
| Action | 先提供打开应用、设置系统音量、播放/暂停/切歌和一个可配置“游戏模式”组合动作 |
| Proactivity | 只实现两类触发：游戏/娱乐会话过长和媒体/任务状态完成；使用冷却、去重与勿扰时段 |
| Memory | 只保存显式确认的首选应用、歌单、音量和勿扰时段，不先做向量数据库或情感记忆 |
| Evidence | 记录输入、決策、动作和最终系统状态，避免用角色话术代替真实成功验证 |

### 需求验证方式的修正

访谈中的评分、功能排序和“愿意付多少钱”只能作为早期线索。展示产品概念后再问用户是否喜欢，容易得到礼貌性肯定。第一轮验证应增加行为证据：

- 首次看到后，用户是否会主动尝试第二条命令；
- 在 3-7 天体验中，每天实际召唤次数和有效动作次数；
- 主动提醒被接受、忽略或立即关闭的比例；
- 用户是否在第二天仍保留桌宠常驻；
- 对比“只有角色”、“角色 + 语音”和“角色 + 真实操作”三个版本，而不只询问假设性购买意愿。

### 下一步

以上述垂直切片为范围写入 V0.1 PRD，并在编码前固定验收条件和埋点；3D 角色、完整长期记忆、多类主动场景和真实机箱控制不进入首个 macOS 开发迭代。

## 2026-09-30：将“游戏模式”从 Hero Scenario 降级为基础 Skill

### 问题

用户指出很多电脑、主板和外设软件已经提供一键游戏模式。因此，“打开应用 + 调节音量 + 执行预设”虽然能验证执行链，但不足以证明 BoxAgent 的产品必要性，也不构成可辩护的差异化。

### 修正结论

“游戏模式”保留为一个容易理解的基础 Skill 和执行测试，但不再作为首个 Hero Scenario。BoxAgent 需要验证的核心能力应当是：

> 它能否理解电脑和娱乐上下文，把原本冰冷的运行状态转换成有角色、有记忆、有时机感的陪伴。

电脑控制是 Agent 的手，不是产品本身。

### 新的候选 Hero Scenario

```mermaid
sequenceDiagram
    participant U as 用户
    participant M as macOS/娱乐应用
    participant B as BoxAgent
    participant A as Avatar

    U->>M: 启动游戏、视频或音乐
    M->>B: 应用、媒体与会话状态变化
    B->>A: 切换对应情绪与动作
    Note over B,A: 大部分时间只表现，不打断用户
    M->>B: 有意义事件或会话结束
    B->>B: 规则/JEV/DeepSeek 判断是否介入
    B-->>U: 简短反应、回顾或建议
    B->>B: 仅保存用户确认的偏好或会话记忆
```

可用的首次演示是：角色识别用户开始听音乐或进入某个娱乐应用，切换为相应状态；在过程中保持安静；在切歌、播放结束、长时间使用或用户返回时，只有判断为值得介入才用一句话或动作响应；用户明确表达喜好时再写入偏好记忆。

### 功能重排

| 顺序 | 能力 | 理由 |
|---|---|---|
| 1 | 娱乐上下文事件层 | 没有可靠事件，角色只能随机表演，主动性也无从判断 |
| 2 | 上下文到角色表现的状态机 | 首先让用户感知“它知道我在做什么” |
| 3 | 低打扰介入策略 | 冷却、去重、勿扰和置信度路由决定它是伙伴还是噪声 |
| 4 | 轻量 Episode Memory | 让下一次互动能延续，但只保存确认信息 |
| 5 | 媒体控制和快捷 Skill | 作为有用的手，但不作为核心叙事 |
| 6 | 通用桌面 Agent | 作为扩展能力，不在首个产品假设中抢占主线 |

### 验证标准

新 Hero Scenario 需回答：

1. 用户能否从角色反应中正确理解它感知到的上下文。
2. 没有文字说明时，表情和动作是否仍能传达意图。
3. 主动介入的接受率、忽略率和关闭率如何。
4. 使用第二天后，用户是否仍希望它常驻。
5. 增加记忆后，用户是否更愿意继续互动，而不是只觉得“它很聪明”。

### 下一步

V0.1 PRD 的主故事应改为“电脑状态被一个有人格的数字生命感知并回应”。“游戏模式”可作为一条快捷 Skill 放在演示中，但不应成为需求价值的主证据。

## 2026-09-30：以 NOMI 重新定义产品类别与开源参考

### 定位修正

用户进一步明确 BoxAgent 不必被限定为娱乐场景。更准确的类比是车端 NOMI：一个有固定形象、随时可被召唤、能表达状态、了解所处环境并可以调用环境能力的统一交互入口。

因此，建议产品类别表述为：

> 电脑座舱里的具身个人 Agent（Embodied Personal Agent for the computer cockpit）。

“具身”在此不表示已有机器人躯体，而是它有稳定可见的角色形象、能通过表情/动作/语音反馈内部状态，并能感知和改变其所在的电脑环境。

### 开源调研结论

未发现由蔚来或其他可靠主体开源的完整 NOMI 等价实现。GitHub 上可检索到少量仿 NOMI 项目，但公开规模、活跃度和功能证据不足以作为产品基座。可复用的开源参考是分层的：

| NOMI-like 层 | 开源参考 | 可借鉴部分 | 不能直接提供的部分 |
|---|---|---|---|
| 角色形象与伙伴体验 | AIRI | 实时语音、角色表现、VRM/Three.js、多平台 Companion 形态与插件化能力 | 宿主电脑的统一信号模型、受控桌面执行和 BoxAgent 的主动判断 |
| 常驻语音与 Skills | OpenVoiceOS | 开源语音助手 Core、Skills、消息总线和可嵌入运行方式 | 可视化角色、多模态表达和电脑上下文模型 |
| 环境信号字典 | COVESA VSS | 用标准语义树描述车辆信号；可类比为 BoxAgent 的 `Computer Signal Specification` | 不包含 Agent、交互策略或人格 |
| 状态订阅与受控执行 | Eclipse KUKSA Databroker | 基于 VSS 的信号服务，读取/订阅状态并写入执行目标；可类比为 `ComputerContextBus` | 不负责模型推理、交互和记忆 |
| 车端应用开发 | Eclipse Velocitas | 容器化车载应用的 SDK、车辆模型与开发流程 | 不是 Companion Agent |
| 座舱操作系统 | Android Automotive OS、Automotive Grade Linux | 车机应用、媒体、多屏、车辆集成和系统服务的平台边界 | 平台本身不等于 NOMI；Android Auto 与运行在车机上的开源 AAOS 也不是同一事物 |

2026-09-30 的 GitHub 公开快照中，AIRI 约 49.9k stars，而 VSS、KUKSA 和 Velocitas 的价值主要来自车载标准和架构，不应用 star 数与消费级 Companion 项目直接比较。

### 对 BoxAgent 架构的影响

BoxAgent 不应复制车机 UI，而应复制“一个长期存在的人格化入口连接整个环境”的系统模式：

```mermaid
flowchart LR
    S[Computer Signals\n应用/媒体/输入/设备/时间] --> B[ComputerContextBus]
    B --> C[Companion Brain\n对话/意图/记忆]
    C --> J[Interaction Policy\n规则 + JEV + DeepSeek]
    J --> R[Avatar + Voice\n表情/动作/语音]
    J --> A[Action Gateway\n权限/确认/执行/验证]
    A --> M[macOS 与应用]
    M --> S
```

其中：

1. `ComputerContextBus` 只负责把系统事实规范化为事件和当前状态，不直接让 LLM 持续观看整屏。
2. `Companion Brain` 维护当前会话、用户偏好、关系状态和待完成承诺。
3. `Interaction Policy` 判断是仅做动作、开口、询问用户、直接执行，还是保持安静；JEV 适合先处理高频、低风险判断，不确定时再路由给 DeepSeek。
4. `Action Gateway` 将桌面能力变成明确的可审计工具，根据风险要求确认，并以真实系统状态验证结果。

### 产品能力重排

| 优先级 | 能力 | 首版结果 |
|---|---|---|
| P0 | 常驻与召唤 | 可见形象、键盘/点击/语音召唤、听见后立即反馈 |
| P0 | 角色状态表达 | 待机、倾听、思考、行动、成功、失败和克制主动状态 |
| P0 | ComputerContextBus | 先统一前台应用、媒体、空闲/返回、会话时长和主机健康事件 |
| P0 | 交互政策 | 安静/动作/语音/询问/执行五级响应，带冷却、去重、勿扰和风险分级 |
| P1 | 受控电脑行动 | 先提供打开应用、媒体与音量操作，后续再接通用桌面 Agent |
| P1 | Episode Memory | 保存用户确认的偏好、近期互动和未完成承诺，可查看、更正和删除 |
| P2 | 多场景 Skills | 娱乐、设备状态、日常问答和轻量办公均作为能力域，不用其中任一个限定产品 |

### 证据边界与下一步

上述开源项目只证明各层有可借鉴的实现，不证明已有可直接复用的完整 NOMI，也不证明 BoxAgent 的产品假设已通过用户验证。下一步应先写 V0.1 PRD，固定一条“随叫随到 + 感知正在发生的事 + 有角色地回应 + 可选受控行动”的跨场景 Hero Journey，再据此拆解 `ComputerContextBus`、交互政策和角色状态机的接口。

## 2026-10-05：核对远端 main、模型可替换性与健壮性基线

### 目标与前态

在开始 memory system 前，核对远端 `main` 是否有新实现，并确认当前代码是否真正支持将桌面规划模型替换为 DeepSeek。

### 远端 main 差异

`git fetch origin main --prune` 后，当前 `zl_dev` 与本地 `main` 仍在 `a640018`，`origin/main` 已前进到 `748df38`，当前分支落后 2 个提交，没有自己领先的提交。

| 提交 | 内容 | 影响 |
|---|---|---|
| `025bc53` | 接入形象商店与运行中换装 | 新增远端目录、资源下载、本地缓存、失败回滚、离线恢复和 6 个测试 |
| `748df38` | README 新增项目愿景和 Roadmap | 明确持续委托、活动时间线和长期记忆仍未实现 |

本轮只刷新了远端引用并在临时目录验证，没有把 `origin/main` 合并到 `zl_dev`，也没有改动现有未跟踪文件。

### 回归基线

| 被测版本 | 命令 | 结果 | 证据边界 |
|---|---|---|---|
| 当前 `zl_dev` | `uv run --script scripts/pet.py --check` | verified，33/33 通过 | 单元/本地替身测试，不包含真实语音、桌面操作和长时运行 |
| `origin/main` 临时快照 | 对 `git archive origin/main` 运行同一 `--check` | verified，39/39 通过 | 新增测试覆盖形象下载提交、离线恢复、损坏缓存、路径/主机校验和图集解码 |

远端测试在模拟断网时会打印预期的 `OSError: 断网` 堆栈，用例最终通过；这是“降级可用”的证据，但日志噪声仍可在后续改善。

### 当前模型边界

当前实际存在三种不同的模型角色：

| 角色 | 当前实现 | 是否可直接换成 DeepSeek |
|---|---|---|
| 实时语音对话 | `QwenVoice` + DashScope Realtime | 否；DeepSeek Flash 的文本/视觉接口不等价于当前全双工音频协议 |
| 桌面任务规划 | `CodexExecutor` 同时包含 Codex Planner、Agent Loop 和 Computer Use 工具传输 | 否；`BOXAGENT_TASK_MODEL` 只把模型名交给 Codex App Server，不是供应商切换开关 |
| 前台窗口摘要 | 本地 MLX Qwen3.5-0.8B | 技术上可新增云端视觉 Provider，但会改变隐私、延迟、成本和断网行为 |

### DeepSeek Flash 当日复核

使用已配置但未打印的 `DEEPSEEK_API_KEY` 执行最小 API 验证：

1. `/models` 返回 `deepseek-flash` 和 `deepseek-v4-pro`。
2. `deepseek-flash` 能产生标准 `tool_calls`，正确调用 `desktop_get_app_state` 并生成 `{"app":"Safari"}` 参数。
3. 向模型回传一条合成工具观察后，它能结束两轮工具循环并输出 JSON。
4. 输出未遵守现有 `RESULT_SCHEMA`：将 `outcome` 写为 `success` 而不是 `completed`，并将 `evidence_steps` 写为文字列表而不是整数步骤编号。

结论：DeepSeek Flash 的工具调用和多轮回传协议能力已再次 verified，但“可直接替换 Codex 完成真实桌面任务”仍未验证，且当前格式偏差证明必须在 Provider 边界增加 schema 校验、有限修复重试和失败收敛。

### 建议开发顺序

```mermaid
flowchart LR
    R[Runtime / Event Bus] --> L[Agent Loop]
    L --> P[Planner Provider\nCodex / DeepSeek]
    L --> T[ComputerUseTransport]
    L --> M[Memory Service]
    T --> C[macOS Computer Use]
    M --> S[(SQLite)]
```

1. **先快进合并 `origin/main`。** 当前分支没有自有提交，可以在保留未跟踪文档的前提下使用 `git merge --ff-only origin/main`，合并后重跑 39 个测试。
2. **拆分 Agent Loop 与工具传输。** 从 `CodexExecutor` 抽出 `Planner`、`ToolTransport` 和供应商无关的结果校验，先使现有 Codex 路径在新接口下保持行为不变。
3. **实现可测的 Memory V0，而不是先做向量库。** 用 SQLite 保存用户明确确认的偏好、设置和未完成承诺，每条记忆带类型、来源、时间、状态和可选过期时间，支持查看、更正、遗忘和重启恢复。
4. **增加 `DeepSeekPlanner`。** 复用同一 Agent Loop、Computer Use 工具、任务初态、预算和结果校验，不让两个模型走两套桌面代码。
5. **再做分层健壮性验证。** 先用确定性替身覆盖超时、断网、无效 JSON、重复工具调用、取消竞态、崩溃重启和记忆冲突，再跑真实桌面配对任务和长时运行。

### Memory V0 的可测边界

| 能力 | 阶段一规则 | 必须测试 |
|---|---|---|
| 写入 | 只保存用户明确要求记住或确认的信息 | 普通闲聊不得自动写入 |
| 类型 | `preference`、`setting`、`commitment` 三类起步 | 错误类型被拒绝，序列化稳定 |
| 更新 | 同一 scope 的新确认值取代旧值，保留修订痕迹 | 冲突不并存为两个“当前真相” |
| 检索 | 先按类型、scope 和时间做确定性检索 | 不依赖 LLM 或 embedding 也能测试 |
| 遗忘 | 软删除后不再进入上下文，可显式彻底删除 | 重启后仍保持删除状态 |
| 证据 | 保留来源事件 ID 和原始用户表达 | 能解释“为什么记得这件事” |

### 健壮性验收层级

| 层级 | 范围 | 进入下一层的条件 |
|---|---|---|
| L0 单元测试 | Memory CRUD/冲突/遗忘、状态机、schema parser、冷却去重 | 确定性用例全部通过 |
| L1 契约测试 | Codex/DeepSeek Provider 共用录制的工具输入输出 | 两个 Provider 都生成同一内部结果类型 |
| L2 故障注入 | API 超时、429、断网、工具失败、非法 JSON、取消与进程重启 | 无虚假成功、无重复副作用、状态可恢复 |
| L3 真实桌面配对评测 | 至少 10 个可重置任务，Codex 和 DeepSeek 同初态/工具/预算 | 成功率差距、延迟、步数、成本和越权数可比较 |
| L4 长时运行 | 2 小时后扩到 8 小时，覆盖语音重连、休眠/唤醒、观察 worker 恢复和资源占用 | 无持续资源泄漏，无过时任务突然执行，退出可收敛 |

DeepSeek 的 go/no-go 应事先固定：若配对任务成功率比 Codex 低超过 10 个百分点，或出现任何未授权高风险动作，就不进入默认路由，而是保留为实验 Provider 并优先修复工具回传与安全策略。

## 2026-10-05：快进同步 main 并验证回归

### 操作

```bash
git merge --ff-only origin/main
git branch -f main origin/main
uv run --script scripts/pet.py --check
```

### 结果

`zl_dev`、本地 `main` 和 `origin/main` 现均指向 `748df38`；形象商店、运行中换装、相关文档和测试已进入当前工作分支。

```text
Ran 39 tests in 3.519s
OK
```

这一结果 verified 合并后的单元/本地替身测试没有回归；真实形象商店 UI、语音、Computer Use 和长时运行本轮未执行。模拟断网的形象商店用例会在通过时打印预期异常堆栈，不影响结果，但可后续降低日志噪声。

未跟踪的实践记录、阶段一 PRD 和 `tmp/` 均保持原状；本轮没有新建 commit，也没有 push 或对外分享。

## 2026-10-05：拆分模型规划接口并接入 DeepSeek

### 目标与实现

目标是让桌面任务的“模型规划”与“Computer Use 工具传输”可独立替换，并在不改变默认 Codex 路径的前提下新增 DeepSeek。

```mermaid
flowchart LR
    R[Runtime] --> F[Executor Factory]
    F --> C[CodexExecutor]
    F --> D[DeepSeekExecutor]
    D --> P[DeepSeekPlanner]
    C --> T[Computer Use Session]
    D --> T
    T --> M[Codex App Server MCP Bridge]
    M --> U[Computer Use]
```

| 文件 | 实现 |
|---|---|
| `boxagent/planner.py` | 新增供应商无关的 `Planner` 协议，并将动态工具转换为 OpenAI-compatible Function Calling schema |
| `boxagent/deepseek.py` | 新增 DeepSeek API 客户端、多轮工具循环、图像观察回传、超时/重试、结果协议修复和 `DeepSeekExecutor` |
| `boxagent/providers.py` | 按 `codex`/`deepseek` 创建 Executor，使 Runtime 和 UI 不再直接绑定 Codex |
| `boxagent/executor.py` | 抽出共用 `computer_use_session()`，DeepSeek 复用相同的工具发现、参数校验、授权、证据记录和最终结果校验 |
| `boxagent/config.py` | 新增 `BOXAGENT_TASK_PROVIDER`、`BOXAGENT_DEEPSEEK_MODEL`、`BOXAGENT_DEEPSEEK_BASE_URL` 和延迟读取 `DEEPSEEK_API_KEY` |
| `boxagent/__main__.py` | 新增 `--task-provider` 和 `--task-model`，装配点经由 Executor Factory 选择实现 |

DeepSeek 只替换桌面任务 Planner；实时语音仍为 `QwenVoice`，本地窗口摘要仍为 MLX Qwen，Computer Use 仍依赖本机 Codex App Server 与闭源执行组件。

### 协议与安全边界

1. DeepSeek 返回的工具名和 JSON 参数仍经过现有动态工具 schema 校验，不能调用未注册工具。
2. 工具操作仍受步数上限、串行锁、取消状态和现有授权策略约束。
3. 截图作为工具观察回传给支持视觉的 DeepSeek Flash，但 base64 不写入事件日志。
4. 最终输出仍必须符合 `completed|blocked|failed + summary + 整数 evidence_steps`；格式错误时最多修复两次，仍失败则结束任务，不将非法结果转成成功。
5. `DEEPSEEK_API_KEY` 在发起 DeepSeek API 请求时才从环境或 `.env.local` 读取，不传给 Computer Use 子进程。

### 失败发现与修复

首次真实 Computer Use 尝试在进入 DeepSeek 前失败，错误为工作区固定的 `.runtime/codex-0.153.0/codex` 已不存在。本轮新增运行时解析器，依次查找：

1. `BOXAGENT_CODEX_BIN`。
2. 原有工作区固定运行时。
3. Codex 插件的 App Server 运行时。
4. `PATH` 中同时存在 sibling `codex-code-mode-host` 的 `codex`。

当前找到并实际使用了 Codex 插件运行时 `0.160.0`；只有同时存在 `codex-code-mode-host` 才会被接受，避免误用当前 `PATH` 中缺少配套 host 的 `codex-cli 0.150.1`。

### 验证

| 检查 | 结果 | 边界 |
|---|---|---|
| Python 语法编译 | verified | `python3 -m compileall -q boxagent tests` 通过 |
| 全量本地替身测试 | verified | 47/47 通过；原 39 项未回归，新增 8 项覆盖 Provider 选择、工具 schema 转换、图像回传、非法参数、结果修复阶段禁止新动作、共用校验和运行时选择 |
| 补丁与凭据扫描 | verified | `git diff --check` 通过；本次 tracked diff 未命中密钥格式，扫描既有文档的唯一命中是路径 `voice-task-*` 中的文本假阳性 |
| 运行时文档一致性 | verified | `docs/setup.md` 已从“固定 0.153.0”更新为与代码一致的四级解析顺序 |
| 真实 DeepSeek API + 假工具 | verified | `deepseek-flash` 调用 `desktop_get_app_state`，回传后生成通过严格校验的 `completed` 结果 |
| 真实 DeepSeek + 真实 Computer Use 只读链路 | verified | 只允许一次 `desktop_list_apps`；`outcome=completed`、`steps=1`、`evidence=1`、`tool_errors=0` |

只读冒烟测试不证明 DeepSeek 已可以默认替代 Codex；尚未验证点击/输入等真实副作用、视觉坐标稳定性、取消中的 API 请求、多任务成功率和与 Codex 的公平配对评测。

### 使用方式

```bash
BOXAGENT_TASK_PROVIDER=deepseek \
BOXAGENT_DEEPSEEK_MODEL=deepseek-flash \
uv run --script scripts/pet.py
```

也可用 `--task-provider deepseek --task-model deepseek-flash`。切回默认 Codex 时不设 `BOXAGENT_TASK_PROVIDER`，或显式设为 `codex`。

### DeepSeek 一键启动脚本

新增 `scripts/run-deepseek.sh`，从任意工作目录调用时都会定位项目根目录，检查 `uv` 和 `DEEPSEEK_API_KEY`，然后固定以 `deepseek` Provider 启动。脚本不 `source` `.env.local`，避免把配置文件当作 shell 代码执行；密钥仍由 `boxagent/config.py` 延迟读取。

```sh
./scripts/run-deepseek.sh
```

验证结果：`sh -n scripts/run-deepseek.sh` 通过；从 `/tmp` 直接运行脚本的 `--help` 成功，证明不依赖当前工作目录；`./scripts/run-deepseek.sh --check` 执行全量本地替身测试，47/47 通过。该检查验证启动与参数链路，未再次打开桌宠 UI 或执行新的真实桌面动作。

## 2026-10-05：Jev-Mem 本地启动与模块化可行性

### 拉取与环境

将 [libingzheren/Jev-Mem](https://github.com/libingzheren/Jev-Mem) 浅克隆到 Git 已忽略的 `.runtime/jev-mem-src`，固定当前提交 `7ab0c73c6d8f4f611ad252c1e6ba8083f8df0e44`。使用 Python 3.12 创建独立 `.runtime/jev-mem-venv`，通过 `uv pip install -e .runtime/jev-mem-src` 安装成功。

完整环境包含 62 个包，主要重依赖为 Torch、Transformers、Sentence Transformers、FAISS、OpenAI SDK 和 TypeSafe SDK；虚拟环境占用约 931 MB，上游源码约 7 MB。

### 实际运行结果

1. 首次使用相对解释器路径且切换到上游工作目录后，启动因路径无效失败；改为绝对路径后成功。
2. `python -m jev_mem.demo` 离线 demo 成功写入 4 条 observation，建立语义、时间和实体关系，完成检索、预算分配与 `evidence_sufficient` 停止判断。此 demo 使用 mock System-One 和 mock embedding，不代表真实 Jev 质量。
3. 通过公共 API `JevMemSystem` + `JevMemConfig` 在离线模式写入 2 条中文记忆、检索并持久化成功；未配置 OpenAI 时只返回检索证据，不进行 System-Two 答案合成。
4. `uv run --with-editable .runtime/jev-mem-src --script scripts/pet.py --check` 成功，BoxAgent 与 Jev-Mem 依赖合并后现有 47/47 测试通过。

### 直接集成判断

代码层面可以直接导入：上游公开 `JevMemSystem.build_memory_from_conversation()`、`query()`、`save_memory()` 和 `load_memory()`。但不建议直接在 AppKit 桌宠主进程中初始化完整实现：

| 检查 | 结果 | 影响 |
|---|---|---|
| 公共 API 冷导入 | 约 35.10 s，最大 RSS 约 450 MB | 会显著拖慢桌宠启动 |
| 完整独立环境 | 约 931 MB | 不宜合并进当前 PEP 723 轻量宿主 |
| `TYPESAFE_API_KEY` | 当时 missing，已 superseded | 该阶段只验证 mock controller；后续已配置并验证真实 Jev System-One，见下文 |
| `OPENAI_API_KEY` | missing | 上游 System-Two 答案生成不可用；可在 BoxAgent 适配层改用已配置的 DeepSeek |
| 中文单样本 | 可检索，但排名将“气泡提醒”放在“简洁回答”之前 | 不能由一次跑通推断中文检索质量合格 |

建议架构是 `Runtime -> MemoryService 异步接口 -> 独立 Jev-Mem Worker`，而不是在 UI 主进程内直接 import。Worker 常驻后处理 build/query/save/load，System-One 先在 mock 与确定性 fallback 下接口化，获得 TypeSafe Key 后再验证真实 Jev；System-Two 通过 BoxAgent 适配器改用 DeepSeek，避免为同一系统再引入一套 OpenAI Key。记忆缓存必须留在 `.runtime/` 且只加载可信本地数据，因为上游持久化包含可执行序列化风险边界。

## 2026-10-05：实现 Jev-Mem Worker 适配层

### 实现

| 文件 | 责任 |
|---|---|
| `boxagent/memory.py` | `MemoryService` 异步契约，子进程启停、串行请求、超时、协议校验和有限环境变量传递 |
| `scripts/jev_mem_worker.py` | 把仓库内置 `JevMemSystem` 封装为 JSONL `health/remember/query/save/shutdown` 协议 |
| `scripts/setup-jev-mem.sh` | 为仓库内置 Jev-Mem 创建独立 uv 环境，并可幂等重复安装 |
| `tests/test_memory.py` | 用轻量假 Worker 验证协议往返、顺序、输入拒绝、错误收敛和强制 Jev 时的密钥门禁 |

Worker 只向上游传递运行所需的环境变量；`TYPESAFE_API_KEY` 可从进程环境或 `.env.local` 读取，不传递 DeepSeek 和 DashScope 密钥。`auto` 在缺少 TypeSafe Key 时明确使用 mock backend，显式 `jev` 模式缺少密钥则在启动前失败。

### 验证与失败修复

1. 首次重复执行安装脚本时，`uv venv` 因已有虚拟环境而失败；脚本改为只在解释器不存在时创建环境，之后重复执行成功。
2. 首次真实 Worker 关闭后，系统 Python 3.9 报告子进程 pipe 在 event loop 关闭后才析构；适配器增加 stdin 关闭、等待与 stdout EOF 回收，使用 Python 3.12 重跑时无该警告。
3. 真实 Worker 在 mock System-One 下写入 2 条中文记忆，查询“用户喜欢怎样的回答？”的第一条证据为“用户偏好简洁直接的回答。”。
4. 关闭 Worker 后以同一 cache 启动新进程，`health.memory_count=2`，查询仍返回同一首条证据，证明跨进程持久化恢复通过。
5. `uv run --script scripts/pet.py --check` 现为 51/51 通过。

当时边界：这一步只完成 Worker 适配层，尚未将记忆写入/检索工具接入 `Runtime` 和语音，也未将检索证据注入 Codex/DeepSeek Planner。真实 Jev System-One 当时因缺少 `TYPESAFE_API_KEY` 未验证；该结论已被下一节的真实联调 supersede。

## 2026-10-05：验证真实 Jev System-One

### 目标与配置

验证 Worker 在非 mock 模式下能否使用 TypeSafe Jev 完成写入决策和检索路由。`TYPESAFE_API_KEY` 已以脱敏配置项存在 Git 忽略的 `.env.local`，文件权限为 `600`；密钥未写入命令、日志、测试数据或本记录。

冒烟测试强制使用 `JevMemWorker(backend="jev")`，以独立缓存写入两条虚构用户偏好，再询问“测试用户希望助理怎样回答？”。证据保存在 Git 忽略的 `.runtime/jev-real-smoke-20261005/`。

### 真实调用证据

| 检查 | 结果 | 证据边界 |
|---|---|---|
| Worker 后端 | `health.backend=jev` | 显式 `jev` 模式，不允许因缺少 Key 自动切到 mock |
| 写入 | `admitted=2`、`rejected=0`、`memory_count=2` | 仅两条合成中文观测，不代表长期记忆质量 |
| 检索 | 首条命中“回答简洁，并优先给出可执行建议” | 单问题功能冒烟，尚无多轮、矛盾、遗忘或规模评测 |
| 决策来源 | 5/5 `source=jev`，返回模型 `jev-1.13.0` | 写入侧 2 次 `memory_type` + 1 次 `relations`；读取侧 1 次 `routing` + 1 次 `stopping` |
| 降级 | 0 个 `jev_fallback`，检索 `fallback_events=[]` | 证明这一次请求未降级，不代表长时运行无失败 |
| Jev 用量 | 合计 input 3306 tokens，output 425 tokens | 来自上游 `decisions.jsonl` 中 5 次 `jev_decision` 的 usage 汇总 |
| 延迟 | 冷启健康检查 32.955 s；写入 2.539 s；检索 0.726 s；总计 36.220 s | 冷启主要包含本地 embedding 模型加载；只是单次本机观测，不是稳定性指标 |

Worker stderr 只有 embedding 模型加载、一条上游 API 更名警告，以及未配置 `OPENAI_API_KEY` 的 System-Two 警告；未发现 TypeSafe 认证信息或请求正文泄漏。本次 BoxAgent 只使用 Jev System-One 做决策，检索返回 evidence/context，未调用上游 OpenAI System-Two 生成最终答案。

联调后执行 `uv run --script scripts/pet.py --check`，51/51 项测试通过；当时的 Worker 入口现已收敛为 `scripts/jev_mem_worker.py`，同等 `compileall` 和 `git diff --check` 通过。对 tracked diff 扫描 TypeSafe Key、DeepSeek Key 和 Bearer Token 模式，命中数均为 0。

### 结论与下一步

真实 Jev 后端已在 Worker 边界内 verified，不再是“仅 mock 协议跑通”。当时的下一步是将 `remember_memory`、`recall_memory`、`forget_memory` 接入 Runtime/语音工具；该步骤已在下一节完成。Planner 自动注入与冲突、更新、遗忘评测仍未完成。

## 2026-10-05：将 Jev-Mem 接入 Runtime 和语音工具

### 产品边界

当前阶段统一使用文本 observation：语音转写、未来的截图摘要和桌面行为结果都可通过同一个文本边界进入记忆，本次不扩展原生图像/音频存储。当前只支持用户显式记忆，不自动把普通闲聊、屏幕摘要或桌面操作写入长期库。

```mermaid
flowchart LR
    V[Qwen 实时语音] --> T[remember / recall / forget tools]
    T --> R[Runtime 校验与最小化回传]
    R --> M[MemoryService]
    M --> W[Jev-Mem JSONL Worker]
    W --> J[TypeSafe Jev System-One]
    W --> S[(本地持久化)]
```

### 实现与安全约束

| 改动 | 行为 |
|---|---|
| `boxagent/__main__.py` | 在唯一装配点创建懒启动 `JevMemWorker` 并交给 Runtime |
| `boxagent/runtime.py` | 实现文本长度校验、结果最小化、错误收敛和关闭清理；不向语音泄漏 Worker trace 或内部 metadata |
| `boxagent/voice.py` | 新增 `remember_memory`、`recall_memory`、`forget_memory` 工具与明确调用约束 |
| `boxagent/memory.py` | `MemoryService` 增加按精确 ID 删除的 `forget()` 契约 |
| `scripts/jev_mem_worker.py` | 删除 graph node、vector 和 keyword postings，立即持久化并记录脱敏 `memory_forgotten` 审计事件 |

删除不接受模糊查询。Runtime 会记录本进程中 `recall_memory` 实际返回过的 ID；`forget_memory` 只能删除这些 ID。语音指令还要求匹配不唯一时先向用户确认。这能阻止幻觉 ID 直接触发删除，但尚不是独立的交互式确认机制。

隐私边界：图、向量和关键词索引持久化在本机，但真实 Jev 模式会将写入分类、关系判断、读取路由和停止判断所需的文本发送给 TypeSafe；语音回忆时，Runtime 挑选后的 `id/content/timestamp` 会作为工具结果返回当前千问 Realtime 会话。所以“本地持久化”不等于“全本地处理”。

### 验证

1. 本地替身测试覆盖 Runtime 三个工具、最小化回传、未检索 ID 拒绝、Worker 图/向量/关键词索引删除和进程退出清理。`uv run --script scripts/pet.py --check` 结果为 56/56 通过。
2. 真实端到端冒烟从 `Runtime.handle_tool()` 进入，强制使用 Jev 后端：写入 1 条合成偏好成功，检索返回精确 ID，删除后 `memory_count=0`；重启 Worker 后仍为 0，证明图、向量与索引删除已持久化。
3. 该真实链路产生 3 次 `jev_decision`（`memory_type`、`routing`、`stopping`），全部 `source=jev`，无 fallback；写入→检索→删除耗时 51.165 s，其中包含首次冷启。重启验证又发生一次本地模型冷启，不计入该数字。
4. `python3 -m compileall -q boxagent tests scripts/jev_mem_worker.py` 和 `git diff --check` 通过。脱敏验证证据保存在 Git 忽略的 `.runtime/jev-runtime-smoke-20261005/`。

证据边界：端到端测试经过了与真实语音工具相同的 `Runtime.handle_tool()` 入口，但未在本轮额外调用千问 Realtime 来验证模型是否会在自然对话中正确选择三个工具。记忆也尚未自动注入 DeepSeek/Codex Planner，普通闲聊与屏幕摘要不会自动入库。

## 2026-10-05：记忆看板接入位置与图数据边界

### 现状核对

仓库没有 HTTP/Web 管理后台。当前 `boxagent.ui.backend_bridge.BackendBridge` 是 AppKit 主线程与 asyncio 后台线程之间的调度桥，不是可对外暴露的服务器。现有可复用的产品入口是右键/菜单栏菜单与独立 AppKit 窗口，形象商店已使用这一模式。

Jev-Mem 确实使用图结构：当前上游以 NetworkX `MultiDiGraph` 实现，支持 `EVENT / EPISODE / NARRATIVE / ENTITY / SESSION` 节点，以及 `TEMPORAL / SEMANTIC / CAUSAL / ENTITY` 边。本地真实冒烟样本的 `graph.json` 包含 2 个 `EVENT` 节点和 2 条双向时序边（`PRECEDES / SUCCEEDS`）；向量另存在 FAISS 持久化中。

### 已实现架构

```mermaid
flowchart LR
    MENU[右键/菜单栏：记忆看板] --> UI[MemoryDashboardWindow]
    UI --> B[Desktop Backend.submit]
    B --> R[Runtime.memory_snapshot]
    R --> M[MemoryService.inspect]
    M --> W[Jev-Mem Worker]
    W --> G[(Graph + Vector + Keyword Index)]
```

1. Worker 已新增只读 `inspect` 协议，返回限量、脱敏的节点、边和统计；节点仅含 `id/type/content/timestamp/source`，边仅含 `id/source/target/type/subtype`，不返回 embedding、`raw_content` 或完整内部 metadata。
2. Runtime 已提供 `memory_snapshot()` 与看板专用 `delete_memory_node()`；所有查询和删除仍经过 `MemoryService`，UI 不直接读写 `graph.json`，也不与 Worker 争用持久化文件。
3. `Desktop.makeMenu()` 已在“形象商店…”之后增加“记忆看板…”。同一入口同时出现在 macOS 右上角 `◉` 菜单和桌宠右键菜单，打开独立 `MemoryDashboardWindow`；没有新建 Web Server 或监听端口。
4. V1 界面已实现“左侧时间线/搜索 + 中间选中记忆的一跳关系图 + 右侧详情/来源/类型/删除”。初始列表最多返回 100 个节点，选中后的子图最多返回 40 个节点、120 条边。
5. 删除复用已验证的精确 ID `forget` 通路，并在执行前显示原生不可撤销确认框。图编辑、手工改边和批量删除仍不在 V1 范围内。

### 验证

```bash
uv run --script scripts/pet.py --check
uv run --script scripts/pet.py --check-ui
```

1. 本地测试为 60/60 通过，新增覆盖脱敏字段、搜索与数量限制、空图、选中节点一跳完整性、Runtime 快照和精确删除。
2. `--check-ui` 使用合成的 3 节点/2 边记忆图，真实打开 AppKit 看板并通过 31 项界面检查；渲染结果保存在 `.runtime/pet/ui-check/memory-dashboard.png`。该测试不启动真实 Jev，不读写用户记忆。
3. 当前产品缓存只读冒烟返回 0 节点、0 边，验证空状态。随后对隔离的历史合成 Jev 缓存执行同一 `inspect`，返回 2 节点、2 边；字段集合与上述脱敏合同一致。
4. `python3 -m compileall -q boxagent tests scripts/jev_mem_worker.py` 通过。窗口截图还经过人工明暗对比检查，并修复了深色模式下操作按钮文字对比度不足的问题。

证据边界：看板的读取、搜索、详情和图渲染已通过真实 AppKit 冒烟；为避免破坏数据，自动 UI 测试没有点击最终删除确认。删除后的图/向量/关键词索引一致性由 Worker 单元测试和此前真实端到端删除冒烟覆盖。当前产品缓存为空，因此尚未在用户自己的非空记忆数据上做交互验收。

## 2026-10-05：对标 MiraJelly 形成架构重构方案

本轮只读审查 `/Users/bytedance/MiraJelly` 的顶层进程边界、Engine composition/lifecycle、Chat turn preparation、Memory Snapshot、记忆派生索引和 AST 架构门禁，并与 BoxAgent 当前模块职责和代码规模对照；没有修改运行代码。

结论是采用“可拆进程的模块化单体”：先在当前 Python 进程内建立 Host/Engine 逻辑边界、Task Execution Kernel、统一生命周期、typed events、Conversation/Context 与 canonical Memory Ledger；等硬件屏幕或第二客户端成为实际需求后，再将 Engine 物理拆分。MiraJelly 的三栈和模块数量不直接复制，其 `app/electron/main.ts` 约 5,530 行也作为入口继续膨胀的反例保留。

完整方案、阶段、风险、测试门禁、修改量估算与待对齐决策见 `docs/BoxAgent-架构重构方案.md`。本节“尚未执行”的结论已被下一节 supersede。

## 2026-10-05：直接重写 Task Execution Kernel

### 决策与前态

用户明确要求重构时不保留新旧兼容层，只保持用户可见功能、结果合同、证据验证、授权、取消、日志和 Provider 选择行为。重写前 `DeepSeekExecutor` 继承 `CodexExecutor`，后者同时拥有 App Server 进程、RPC、工具网关、任务生命周期、结果策略和日志。

### 实现

| 边界 | 新实现 |
|---|---|
| Task Feature | `features/task/kernel.py` 统一拥有任务生命周期、串行工具调用、观察记录、取消、诊断和终态文件；`result_policy.py` 独立验证结果及证据 |
| Computer Use Adapter | `adapters/computer_use/codex_app_server.py` 只拥有 App Server 进程、RPC、MCP 发现、授权回调和 turn 清理 |
| Provider Adapter | `adapters/providers/codex.py` 与 `deepseek.py` 为同级 Planner；DeepSeek 不再继承任何 Codex Executor |
| Composition | `bootstrap/providers.py` 正交组合 Planner 与 Computer Use Session，`__main__.py` 直接使用新入口 |
| 删除 | `boxagent/executor.py`、`deepseek.py`、`planner.py`、`providers.py` 已删除；未提供 import alias 或兼容 façade |

```mermaid
flowchart LR
    R[Runtime] --> B[bootstrap/providers]
    B --> K[Task Kernel]
    B --> P1[Codex Planner]
    B --> P2[DeepSeek Planner]
    B --> CU[Codex App Server Session]
    K --> P1
    K --> P2
    K --> CU
    CU --> MCP[Computer Use MCP]
```

### 验证

```bash
.venv-pet/bin/python -m compileall -q boxagent tests
uv run --script scripts/pet.py --check
git diff --check
```

结果为 63/63 通过。新增测试覆盖：Provider 同级无继承、旧模块确实删除、Feature 不反向依赖 Adapter/Bootstrap、Codex native turn 边界、DeepSeek 经共享工具网关完成一次 fake 图文工具链、证据策略、取消、授权、空表单自动授权门禁、清理超时和终态诊断文件。

随后执行不调用任何桌面工具、也不启动模型 turn 的真实传输冒烟：新 `CodexAppServerSession` 启动本机 App Server，发现 10 个 Computer Use 工具（`drag/get_app_state/list_apps/perform_secondary_action/type_text/click/set_value/scroll/select_text/press_key`），确认进程运行后立即关闭，最终 `returncode=0`、`cleanup=not_needed`。这验证了重写后的真实进程启动、MCP 发现与关闭链路。

第一次误用系统 Python 3.9 执行，因项目代码使用 Python 3.11+ 的 `asyncio.timeout` 而失败；`finally` 仍将 App Server 正常关闭。改用项目 `.venv-pet/bin/python`（Python 3.12）后通过。该失败说明独立诊断命令也必须使用项目环境，不能把系统 `python3` 当成启动入口。

证据边界：自动化测试验证了重写后的合同与完整 fake 链路，真实无动作冒烟验证了 Computer Use 传输，但本节没有执行会操作真实应用的 Codex/DeepSeek 配对任务。重写前的真实 DeepSeek `list_apps` 结果只能证明底层方案曾跑通，不能替代重写后真实 Provider 任务冒烟。本节的 `bootstrap/providers.py` 与 `Runtime` 结构已被下一节的完整目录迁移 supersede。

## 2026-10-05：完成推荐目录结构与生产切换

### 目标与前态

继续执行完整架构重构，而不是停留在 Task Kernel。前态仍存在根级 `runtime.py`、`desktop.py`、`voice.py`、`context.py`、`memory.py` 等职责中心；Adapter 和 UI 还会反向读取 bootstrap 配置，推荐目录缺少 Provider Registry，Conversation/Storage 只有设计没有可执行合同。

### 实现

1. 删除全部旧根级业务模块，不提供 import alias 或新旧兼容 façade；根目录仅保留 `__init__.py`、`__main__.py` 和包目录。
2. 将应用拆为 `core/`、`contracts/`、`harness/`、`runtime/`、`features/`、`adapters/`、`engine/`、`ui/` 与 `bootstrap/`；保留独立的角色 `appearance/` 与形象商店 `pets/`。
3. `bootstrap/composition.py` 成为生产对象装配点；`bootstrap/settings.py` 生成不可变 `Settings`，环境变量和 `.env.local` 不再由 Adapter 或 UI 读取。
4. 新增 `adapters/providers/registry.py`，Codex、DeepSeek 与 Qwen 通过显式 Registry 配置；Computer Use Session 与 Tool Gateway 分离。
5. `ApplicationLifecycle` 统一启动 SQLite，并按 Perception → Task → Voice → Memory → Database 顺序关闭；关闭成功后重复调用不再重复释放资源。
6. Conversation SQLite migration/Repository、Context Assembler、UI State Projection 已有确定性测试。它们的结构与合同已实现，但生产尚未自动保存 Final Turn，也未把历史/记忆注入 Planner。
7. 增加全仓 AST 门禁：推荐文件必须存在、旧模块必须消失、Feature 不得反向依赖 Adapter/UI/Bootstrap、Adapter 不得依赖 UI/Bootstrap、UI 不得依赖具体 Adapter、子进程只能在 Adapter 中启动、生产级对象只能在 composition boundary 构造、`__main__.py` 保持薄入口。

当前依赖方向：

```mermaid
flowchart TB
    MAIN[__main__.py] --> COMPOSE[bootstrap/composition.py<br/>Host composition]
    SETTINGS[bootstrap/settings.py] --> COMPOSE
    COMPOSE --> UI[ui]
    COMPOSE --> BRIDGE[ui/engine_bridge.py]
    UI --> BRIDGE
    BRIDGE -->|JSONL / Unix Socket| SERVER[engine/server.py]
    SERVER --> BACKEND[bootstrap/backend.py<br/>Engine composition]
    BACKEND --> LIFE[bootstrap/lifecycle.py]
    BACKEND --> HARNESS[harness]
    BACKEND --> RUNTIME[runtime]
    BACKEND --> ADAPTERS[adapters]
    LIFE --> FEATURES[features]
    UI --> CORE[core + contracts]
    HARNESS --> RUNTIME
    HARNESS --> FEATURES
    ADAPTERS --> FEATURES
    FEATURES --> CORE
```

### 验证

```bash
.venv-pet/bin/python -m compileall -q boxagent tests scripts
uv run --script scripts/pet.py --check
uv run --script scripts/pet.py --check-ui
```

- 编译通过。
- 自动化测试 `76/76` 通过，包含 SQLite 重启/幂等、Context JSON fencing/近期预算、Voice 与 Task 并行投影、生命周期启动/幂等关闭和架构门禁。
- 原生 AppKit 冒烟 `32/32` 通过，覆盖对话窗、任务/授权/失败状态、窗口摘要、菜单入口与记忆看板；脚本最初在打印结果后未退出事件循环，改为 `AppHelper.stopEventLoop()` 后正常以 0 退出。
- 真实无动作 Computer Use 冒烟启动 App Server、发现 10 个工具并关闭，`closed=True`、`cleanup_status=not_needed`；没有启动规划模型或操作应用。

### 证据边界与下一步

本轮验证“推荐目录、依赖纪律和现有用户可见行为”已经切换完成，不等于 Phase 3/4 产品能力已完成。Conversation 表和 Context Assembler 目前可用但未接入真实语音/文字 Turn；Memory 仍以 Jev 为实际真相来源，尚无 BoxAgent canonical ledger；Proactivity 只有合同占位。下一步应沿新边界接通 Final Turn → Conversation Store → Context Assembler → Planner/Voice，并单独评测 DeepSeek/Codex 的真实操作任务。

## 2026-10-05：将 DeepSeek 收敛为 Codex Responses Provider

### 决策与前态

此前 `adapters/providers/deepseek.py` 自己实现 Chat Completions、多轮工具调用、截图回传和结果修复。这意味着替换模型时同时替换了 Agent Runtime，Codex App Server 的 turn 管理、模型工具协议和 DeepSeek 手写循环存在两套行为，无法验证差异究竟来自模型还是 Harness。

本轮将 Agent Runtime 定义收敛为 Codex App Server：`codex` 与 `deepseek` 只表示模型档案和用户可见的任务标签，任务生命周期、工具网关、结果校验和 Runtime 均保持同一套。

### 实现

| 变更 | 状态 |
|---|---|
| 新增不可变 `ModelProfile`，描述模型、Provider、Base URL、Key 环境变量与模型目录 | implemented |
| Registry 对 `codex`、`deepseek` 均创建 `CodexAgentRuntime` | implemented |
| App Server 通过临时 `-c` 覆盖注入 `model_provider`、`wire_api="responses"` 与模型目录 | implemented |
| `DEEPSEEK_API_KEY` 只进入 App Server 子进程环境，命令行、catalog 与日志不含密钥 | implemented，tested |
| 删除手写 `adapters/providers/deepseek.py` 及其 Chat Completions 工具循环测试 | implemented |
| 加入仓库内 `assets/model-catalogs/deepseek.json`，声明 `deepseek-flash` 的 text/image 与 `deepseek-v4-pro` 的 text 能力 | implemented，executed |

官方依据为 [OpenAI Codex 高级配置](https://learn.chatgpt.com/docs/config-file/config-advanced)、[DeepSeek Responses API](https://api-docs.deepseek.com/guides/responses_api/) 和 [DeepSeek Codex 集成](https://api-docs.deepseek.com/quick_start/agent_integrations/codex)。没有执行 DeepSeek 提供的远程安装脚本，也没有修改用户全局 `~/.codex/config.toml`。

### 验证

聚焦单元测试验证两种选择都生成 `CodexAgentRuntime`、DeepSeek 启动参数包含 Responses Provider 配置、真实 Key 不出现在参数或 `ModelProfile.repr`、OpenAI 档案不注入 DeepSeek 配置。

全量命令 `.venv-pet/bin/python -m unittest discover -s tests` 已执行并通过 `76/76`；`.venv-pet/bin/python -m compileall -q boxagent tests` 与 `git diff --check` 也通过。最终用 `./scripts/run-deepseek.sh --check` 从一键入口复验测试集。

随后用本机 `codex-cli 0.160.0` 启动 App Server，加载仓库模型目录并创建 `ephemeral=true`、`sandbox=read-only`、`approvalPolicy=never` 的线程。返回值明确为 `modelProvider=deepseek`、`model=deepseek-flash`、`reasoningEffort=high`。再从 BoxAgent 的生产装配路径启动同一 Profile，成功发现 10 个 Computer Use 工具并正常关闭。本次没有启动模型 turn、没有调用 Computer Use 工具，也没有操作桌面应用；因此只验证了配置解析、Provider 路由和 CU 传输启动，不代表真实 DeepSeek Responses 请求或桌面任务已经通过。

首次使用 `--strict-config` 冒烟失败，原因是用户全局配置已有两个与本轮无关、被 Codex 0.160.0 判定为未知的字段；去掉 strict 后仓库模型档案成功加载。该观察不证明 BoxAgent 配置有误，也未修改全局配置。

## 2026-10-05：让 Codex App Server 长驻并复用 Runtime Thread

### 目标与前态

前态是每个桌面任务各自创建和关闭 Codex App Server：这会重复支付进程启动与工具发现开销，也无法复用 Codex Thread 上下文，并会破坏有利于 Provider Prompt/KV Cache 的稳定前缀。

本轮目标是把“应用级 Runtime 资源”和“任务级执行状态”分开：Engine 持有长驻 Runtime Host，每个任务只租用一个 Session，任务结束时释放回调和 Turn 资源，不结束底层 App Server 进程。

### 实现

| 变更 | 状态 |
|---|---|
| `CodexRuntimeHost` 作为应用级资源由 `ApplicationLifecycle` 统一关闭 | implemented |
| `CodexTaskSession` 仅在任务期间获取独占 lease，结束时不销毁共享进程 | implemented |
| 相同 model、developer instructions 与规范化工具 schema 复用同一 Thread | implemented，tested |
| 模型、SOUL/指令或工具 schema 变化时创建新 Runtime Epoch，避免不同配置混用上下文 | implemented，tested |
| 工具 schema 按名称稳定排序 | implemented，tested |
| 记录 Thread ID、Turn ID、Token Usage 和 Compact 事件 | implemented |

### 执行与证据

完成该节点时执行全量自动化测试：

```text
Ran 88 tests
OK
```

随后用真实 DeepSeek Provider 在同一 Runtime Host 中连续执行两轮只读任务，并对比 App Server PID 与 Codex Thread ID：

```text
same_pid=true
same_thread=true
returncode=0
```

单元测试另外覆盖：相同签名仅调用一次 `thread/start`；人格/指令变化后创建新 Thread；连续任务共享同一进程与 Thread owner；应用关闭时由 Runtime Host 一次性回收进程。

### 证据边界

上述验证只证明同一次 BoxAgent Engine 生命周期内可以复用 App Server 进程和 Codex Thread。现在的 Thread 使用 `ephemeral=true`，Engine 重启后会创建新 Runtime Host；还没有实现跨 Engine 重启的 Thread 恢复。当前也没有基于 Provider 返回值统计实际 KV Cache hit rate，稳定前缀只是结构条件，不是命中证明。Conversation Store 和 Memory Snapshot 也尚未注入真实任务，因此不能把 Thread 复用等同于 BoxAgent 已拥有完整的产品级长期上下文。

## 2026-10-05：拆分 AppKit 宿主与可重启 Engine

### 目标与前态

原 `BackendBridge` 只把 `ApplicationLifecycle` 放到同一 Python 进程的 asyncio 线程中。修改 Harness、Runtime、Memory 或 Feature 代码后必须结束 AppKit 事件循环，因此无法在保留桌宠窗口的同时重载后端。

本轮目标是建立真实进程边界，将“热加载”定义为可审计的 Engine 进程重启，而不是在存活对象和协程中替换 Python 模块。

### 实现

```mermaid
flowchart LR
    UI[AppKit UI Process] --> Bridge[EngineBridge]
    Bridge -->|JSONL over Unix Socket| Server[EngineServer Process]
    Bridge --> Supervisor[EngineSupervisor]
    Supervisor --> Server
    Server --> Lifecycle[ApplicationLifecycle]
    Lifecycle --> Harness
    Lifecycle --> Runtime
    Lifecycle --> Memory
    Lifecycle --> Voice
    Lifecycle --> Perception
```

| 变更 | 状态 |
|---|---|
| 新增版本化 JSONL/Unix Socket 协议，仅暴露白名单命令 | implemented |
| 将 ApplicationLifecycle、Harness、Runtime、Memory、Voice 和 Perception 移入独立 Engine 进程 | implemented |
| AppKit 宿主使用 `EngineApplicationProxy` 保留异步命令与事件投影边界 | implemented |
| Engine 异常退出自动拉起；后端源码变化触发独立重启 | implemented |
| 旧 UI 崩溃后的健康 Engine 可被新 UI 接管；进程锁防止第二个 Engine 篡改活跃 Socket | implemented，tested |
| 重启期间桌宠显示“后台正在重新加载”，重连后用 Engine 快照恢复投影 | implemented |

### 执行与证据

```bash
uv run --script scripts/pet.py --check
```

```text
Ran 92 tests in 3.4s
OK
```

另外使用真实 `.venv-pet` Python 宿主启动 EngineBridge，发送 `health` 和 `state`，再请求一次 Engine 重启。

```text
ui_pid=53749
first_engine_pid=53750
second_engine_pid=53751
engine_restarted=True
ui_survived=True
health=ready
```

随后直接强制结束 Engine 子进程，监督器在约 1 秒内恢复新 Engine：

```text
ui_pid=54459
first_engine_pid=54460
recovered_engine_pid=54464
engine_recovered=True
ui_survived=True
health=ready
```

最后通过真实产品入口启动 AppKit 宿主，进程列表同时出现 Host PID 54668 与 Engine PID 54671；发送 SIGINT 后两者退出，`engine.sock` 被移除，`events.jsonl` 记录 `engine.ready`、`backend.connected` 和 `app.stopped`。

这些证据确认了真实子进程、异常恢复、产品入口和正常关闭边界，但尚不等于已验证运行中的语音流或桌面操作可跨重启继续。当前策略是明确中断这些瞬时状态；Conversation、Memory 和其他 SQLite 状态才能在新 Engine 中恢复。

### 下一步

在稳定的 AppKit 宿主侧实现 Model Manager 和首次引导，先管理已有的本地视觉模型，再将语音拆分为可替换的本地 STT 与云端 Realtime Provider。

## 2026-10-05：开发阶段保持本地 SQLite 与 Jev 存储（已被后续评审部分取代）

### 决策

当时决定先在单机 macOS 上完成产品主链和稳定性验证，不引入云数据库、Docker 或远程同步依赖。该“本地优先”结论仍有效；其中 Conversation 使用 SQLite 的选择已被后续评审改为 JSONL Session Event Log。

| 数据 | 当前存储 | 状态 |
|---|---|---|
| Schema 版本 | `.runtime/pet/boxagent.sqlite3` 中的 `schema_version` | implemented，executed |
| 会话 Turn | SQLite `conversation_turns` | schema/repository implemented；生产写入 planned |
| Jev 记忆图 | `.runtime/pet/memory/jev/graph.json` | implemented，verified |
| Jev 向量与关键词索引 | 同一本地 Jev cache 目录 | implemented，verified |
| 云数据库、跨设备同步、多人数据面板 | 未引入 | deferred |

### 执行与证据

本地数据库已创建 `schema_version` 和 `conversation_turns` 两张表；检查时 `conversation_turns` 为 0 条。这与当前代码状态一致：Repository 和 Context Assembler 已实现并测试，但最终语音/文字 Turn 还没有接入生产写入链路。

### 证据边界与后续触发条件

本决策只覆盖当前本地开发阶段，不等于排除云端。当出现跨设备恢复、真实多用户登录、团队分析或需要服务端主动触发时，再设计云端 store 和同步协议。原定 `Final Turn → SQLite → Context Assembler → Harness` 路径不再执行。

## 2026-10-05：完成 Phase 3 Conversation 与 Context 方案设计

### 目标

在继续改代码前，先单独定义 BoxAgent 的对话真相来源、用户可见会话模型、上下文预算、Runtime Thread 复用和重启恢复边界，避免将 SQLite 接线、Codex Thread 和长期记忆混成同一个概念。

### 初版设计结论（已被后续评审部分取代）

- V0 支持用户手动新建和切换多个 Session；不用时间、前台 App 或语义阈值自动切换。
- 旧 Session 保留自己的 Turn、Summary 和 Runtime Binding，用户之后选中它时可继续使用。
- 短期对话上下文按 Session 隔离；长期记忆按用户级共享，在所有 Session 中可检索，同时保留来源 Session/Turn 用于追溯。
- 每次请求统一为 Interaction；Task 是其中可选的执行记录，不与 Turn 拆成两套用户语义。
- ~~SQLite Final Turns 是 canonical conversation。~~ 后续改为 BoxAgent 自有 JSONL Session Event Log。
- ~~Context 按固定 L0–L5 分层组装。~~ 后续改为依照 Codex Prompt Stack 和 warm/resume/cold 生命周期组装。
- Runtime Conversation 仍是可恢复、可重建的执行状态；BoxAgent 产品会话不能只依赖单一 Provider 的内部格式。

详细文档：[BoxAgent Phase 3：Conversation 与 Context 设计](./BoxAgent-Phase3-Conversation-Context-设计.md)。

### 参考边界

本轮阅读了本地 OpenMira Harness 的 `SessionProcessor → ContextProcessor → AgentRuntime` 分层，以及 MiraJelly 的 canonical ChatSession message、`client_turn_id` 幂等、pending/completed 状态、Memory Snapshot 和 Sidecar session resolver。只借鉴其所有权、幂等和快照边界；没有照搬其“按前台 App + 一小时窗口”的会话切分策略。

### 当前状态

设计当时已修正为手动多 Session + 用户全局长期记忆；尚未实施 Phase 3A–3D，也未改变现有运行行为或 SQLite schema。Conversation 存储与 Context 结构在后续评审中再次修正。

## 2026-10-05：按 Codex Prompt Stack 修正 Phase 3 设计

### 问题

评审发现初版方案混淆了三件事：BoxAgent 产品会话、Codex Thread 内部历史，以及 Runtime 冷启动时才需要的恢复输入。固定 L0–L5 表还会让人误以为每轮都要从 SQLite 读取近期 Turn 和 Summary，再拼成一份大 Prompt。

### 核对证据

本轮读取了 OpenAI 官方 Codex App Server 文档和当前实现：

- 官方将 Thread 定义为一条 conversation，Thread 包含 Turns；`thread/resume` 用于继续已保存的会话。
- 官方说明 Codex 持久化 Thread 使用 JSONL log，并提供 `thread/read/list/resume/compact` API。
- 当前 `boxagent/runtime/codex/app_server.py` 在 `thread/start` 传入 `developerInstructions`、`dynamicTools` 和 model，在 `turn/start` 只传当前 `goal`。
- 当前实现仍设置 `ephemeral=true` 且只保存一个 `thread_id`，所以跨 Engine 重启和按 BoxAgent Session 绑定尚未实现。

### 修正后的决策

1. Conversation 使用 BoxAgent 自有 append-only JSONL Session Event Log；现有 SQLite Conversation prototype 因未接生产而在 Phase 3A 直接替换，不做双写。
2. 不直接解析 Codex 私有 rollout JSONL；通过 App Server Thread API 使用 Codex 自己的历史。
3. Prompt Stack 明确为：Codex Base/System → Codex 运行规则 → BoxAgent Developer Instructions → 工具定义 → Codex Thread 历史 → 当前 User Input。
4. Warm Codex Turn 只发送当前请求和按需 Memory/Perception Evidence，不重复注入近期历史和 Summary。
5. Engine 重启时优先 `thread/resume`；只有 Thread 无法恢复时才从 BoxAgent checkpoint + event log 生成一次 Resume Packet。
6. 删除 `Consumer` 抽象，改为 Codex Desktop、Qwen Voice、Memory Extraction、Proactivity Evaluation 等明确执行路径，各自拥有 Context Builder 和预算。
7. 原 `6000/2000` 字符预算不再作为产品默认事实；预算只对 Memory、Perception、Cold Resume Packet 和 Qwen 恢复输入分别配置，并优先使用 token 计量。

### 当前状态

设计文档与总体架构方案已更新；业务代码、SQLite schema 和现有运行行为均未修改。下一步应从 Phase 3A 的 JSONL Session Store 开始实现，再进入持久化 Codex Thread 与 `thread/resume`。

## 2026-10-05：确认 App Server 轨迹能力并规划本地路径

### 观察

OpenAI 官方 Codex App Server 文档确认：非临时 Thread 会自动持久化，`thread/read(includeTurns=true)` 可读取完整 Turn，`thread/turns/list` 和 `thread/items/list` 可分页读取持久化内容，`thread/archive` 会移动持久化 JSONL，`thread/delete` 会删除 rollout。协议没有要求客户端每轮调用一个额外的“保存”接口。

本机 `CODEX_HOME` 当前未显式设置，观察到默认目录为 `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`，归档目录为 `~/.codex/archived_sessions/`。这只是当前安装的本地观察；BoxAgent 不依赖这些物理文件名作为 API。

当前 `boxagent/runtime/codex/app_server.py` 的工具发现 Thread 和任务 Thread 均传入 `ephemeral=true`，因此现有 BoxAgent Thread 只在当前 App Server 生命周期内复用，不能通过 `thread/resume` 跨 Engine 重启恢复。

### 路径决策

- 源码开发的 `BOXAGENT_DATA_DIR` 默认保持为 `<repo>/.runtime/pet/`；正式 macOS App 使用 `~/Library/Application Support/BoxAgent/`。
- BoxAgent Product Session 写入 `<data>/conversations/`；Jev 写入 `<data>/memory/jev/`。
- Codex 子进程使用 `<data>/runtimes/codex-home/` 作为专用 `CODEX_HOME`，避免 BoxAgent Thread 混入用户日常 Codex 会话。
- `BOXAGENT_CODEX_BIN` 仅负责定位可执行文件，不能与 Codex 数据目录复用同一个配置含义。
- `--log-dir` 只覆盖可轮转的诊断日志，不移动 Conversation、Memory 或 Codex Thread。
- BoxAgent 通过 Thread API 管理 Runtime 轨迹。每个 Session 保存当前 Runtime Binding：通常持续复用同一个 Thread，同时记录 provider、model、Persona 和工具配置版本；只有恢复失败或 Runtime 不兼容时才替换 Thread。

### Codex Memories 边界

官方文档确认 Codex 还提供独立于 Thread rollout 的本地 Memories：后台从符合条件的旧会话生成 Markdown 记忆，默认存放于 `$CODEX_HOME/memories/`，并可在未来会话中注入。当前本机配置已启用 `features.memories`、`generate_memories` 和 `use_memories`，这可以解释 Codex 偶尔读取历史摘要或证据文件的行为，但不代表 App Server 每轮遍历所有 JSONL。

BoxAgent V0 不同时启用两套长期记忆。专用 Codex Home 默认关闭 Codex Memories，由 Jev-Mem 提供用户可见、可追溯、可删除的跨 Session 记忆；Codex Thread 只承担 Session 内历史与 compact。Codex Memories 后续可作为独立 Backend 做对照实验。

### 当前状态

以上为 `planned` 设计，已同步 Phase 3 与总体架构文档；尚未修改 Settings、App Server 启动环境或 `ephemeral` 参数，也未创建、归档或删除任何 Codex Thread。

## 2026-10-05：实现 Phase 3 Context 基础与 Codex Thread 恢复

### 目标与前态

前态只有未接生产链路的 SQLite `conversation_turns` prototype；文字请求不会形成 Product Session Event，Codex Thread 使用 `ephemeral=true`，Engine 重启后无法恢复。长期记忆的自动提取仍处于设计阶段，本轮明确不把 Jev 注入 Context 主链。

### 实现

| 变更 | 状态 |
|---|---|
| 以 `conversations/index.json + sessions/<id>/events.jsonl` 替换 SQLite Conversation prototype | implemented，tested |
| Product Event 使用 schema version、Session 内单调 sequence 和 event ID 幂等 | implemented，tested |
| JSONL 尾行因崩溃截断时保留有效前缀并在下一次写入前修复 | implemented，tested |
| 默认 Session、手动创建/激活/归档、历史读取 Engine API | implemented，tested；UI 入口 planned |
| 文字 Interaction 写入 started、User Final、Assistant Final 和 terminal Event | implemented，tested |
| Session 首次输入生成标题；Session 与 Runtime Binding 分开持久化 | implemented，tested |
| Codex 任务 Thread 改为 `ephemeral=false`，使用 `<data>/runtimes/codex-home` | implemented，verified |
| Engine 重启后使用已保存的 Thread ID 调用 `thread/resume` | implemented，verified |
| Warm/resumed Thread 只发送当前请求；恢复失败并新建 Thread 时才附加 Resume Packet | implemented，tested |
| `MemoryEvidenceProvider` 返回空列表，`MemoryExtractionSink` 不执行任务 | implemented；自动提取与记忆注入 deferred to Phase 4 |

### 执行与证据

```bash
python3 -m compileall -q boxagent tests scripts/jev_mem_worker.py
uv run --script scripts/pet.py --check
```

```text
Ran 101 tests in 2.665s
OK
```

测试覆盖多 Session 隔离、Event ID 幂等、JSONL 尾行恢复、文字任务最终事件、Runtime Binding、专用 `CODEX_HOME`、新 Product Session 不误用其他 Session 的 Thread，以及 `thread/resume` 请求结构。

随后使用真实 Codex App Server 和 DeepSeek Profile 做无桌面操作的持久化冒烟：第一个进程创建 Thread 并完成一个最小 Turn，关闭后由第二个进程从相同专用 `CODEX_HOME` 恢复。

```text
first_result_nonempty=true
resumed=resumed
same_thread=true
rollouts_before_resume=1
```

第一次仅执行 `thread/start`、没有创建 Turn 的探测得到 `same_thread=false` 且没有 rollout；这确认 Thread 必须产生实际 Turn 后才有可恢复记录。另一次误用系统旧版 `python3` 遇到 Python 3.12 union type 语法错误，最终固定使用 `uv run --python 3.12` 完成验证。

### 证据边界与下一步

当前结果证明文字链路拥有持久 Product Session、最终消息记录和可跨 Engine 进程恢复的 Codex Thread。尚未实现 Qwen 最终转写/回答落盘、Qwen 与 Codex 的增量上下文同步、Summary Checkpoint、会话切换 UI 和 Notification Outbox，因此 Phase 3 尚未整体完成。下一步先完成 Phase 3C 的语音最终事件与跨 Runtime cursor，再实现 Session UI；自动 Memory Extraction 继续留在 Phase 4。

## 2026-10-05：完成 Phase 3C 语音上下文与跨 Runtime 增量

### 决策

自动 Memory Extraction 不进入当前响应链路，也不在本阶段决定“只记 User”还是“同时记 Agent”。Phase 3 只保证用户和 Assistant 的最终可见消息进入 Product Session Event Log；Phase 4 再将完整 Interaction 作为有界输入，异步提取候选记忆。这使记忆模型的延迟不会阻塞当前回复。

### 实现

| 变更 | 状态 |
|---|---|
| Qwen 最终用户转写、Assistant 最终回答与 Interaction 终态写入 JSONL Event Log | implemented，tested |
| `response_id` 与 Interaction 绑定，隔离 barge-in 后的迟到取消事件 | implemented，tested |
| Qwen 委托 Codex 时沿用原 Interaction，不重复写 User Message，terminal Event 记录实际 Task ID | implemented，tested |
| Codex warm/resumed Thread 只注入 `context_cursor` 之后的跨 Runtime Final Messages | implemented，tested |
| Qwen 新建 Realtime 连接时注入有界的原生 user/assistant message items | implemented，tested |
| 取消的 response 不写 Assistant Final；工具结果后的第二个 Qwen response 不重复完成 Interaction | implemented，tested |

### 执行与证据

```bash
python3 -m compileall -q boxagent tests scripts/jev_mem_worker.py
uv run --script scripts/pet.py --check
git diff --check
```

```text
Ran 111 tests in 2.770s
OK
```

测试覆盖 Qwen 直答、barge-in、旧 response 迟到、Qwen→Codex 委托、warm Thread delta 和 Qwen 重连恢复包。这是确定性合同验证；本轮没有连接真实 DashScope 音频会话，因此不声称已验证实际播放回执。

### 剩余边界

Summary Checkpoint、会话选择 UI、持久化 Notification Outbox 和 playback receipt 仍未实现。这些不阻塞当前 Session 内的文本/语音短期连续性，但后台任务在断线或崩溃后的可靠通知仍需 Phase 3D 完成。

## 2026-10-06：真实端到端使用验证揭示 Qwen 事件顺序缺陷

### 目标与隔离

使用独立数据目录 `.runtime/e2e-20261006.wSrhGf/`，不读写日常 BoxAgent Session。真实启动 Engine、DeepSeek Flash、Codex App Server 和 macOS Computer Use，并使用系统计算器执行可逆的低风险任务。语音路径使用 macOS 本地合成的 16 kHz PCM 中文语音，连接真实 Qwen Realtime。

### DeepSeek + Codex + Computer Use 三轮链路

| 轮次 | 用户目标 | 实际终态 | 屏幕核验 |
|---|---|---|---|
| 1 | 打开计算器并计算 `137+248` | succeeded | 表达式 `137+248`，结果 `385` |
| 2 | “把刚才的计算结果乘以 2” | succeeded | 表达式 `385×2`，结果 `770` |
| 3 | Engine 重启后“把刚才的结果减去 70” | succeeded | 表达式 `770-70`，结果 `700` |

三轮均写入完整 `interaction.started → User message.final → Assistant message.final → interaction.finalized(succeeded)`。Session Event sequence 从 1 连续增长到 12。第一轮建立 Thread，第二轮记录 `runtime_epoch_reused`，关闭 Engine 并启动新 PID 后，第三轮记录 `runtime_thread_resumed`。三轮 Thread ID 一致，`runtime-bindings.json` 的 `context_cursor` 最终为 12，且专用 Codex Home 中只有一份 rollout。

这证明当前文字桌面主链能真实操作 macOS 应用、继续同 Thread 上下文，并在 Engine 跨进程重启后恢复。这仍是单应用、单 Session、三轮冒烟，不等于广泛任务集的稳定性证明。

### Qwen Realtime 真实验证与失败

直接 Provider 验证成功连接 `qwen-audio-3.0-realtime-plus`，ASR 得到“你好，请用一句简短的话介绍你自己。”，并收到 Assistant Final 与 `response.done`。真实事件顺序是：

```text
response.created
conversation.item.input_audio_transcription.completed
response.audio_transcript.done
response.done
```

但通过 `ApplicationLifecycle → VoiceService → ConversationService` 运行时，`response.created` 到达时 `user_final` 尚未创建 Interaction。当前 `VoiceService` 因此无法保存 `response_id → Interaction` 映射；后续虽然 UI 已显示 Assistant 文本，Event Log 只有 User Final，没有 Assistant Final 和 `interaction.finalized`。下次 Engine/Conversation 恢复只能将该 Interaction 追加为 `interrupted`。

这是真实集成缺陷，说明新增确定性测试使用了错误的 Provider 事件顺序。Phase 3C 应从 `implemented` 回退为 `partial`；在进入自动 Memory 前，必须先实现“先到 response 的暂存绑定”并使用真实事件序列增加回归测试。否则自动 Memory Extractor 将看不到完整 Interaction。

### Host UI 边界

产品 Host 进程已从真实入口启动，并成功接管已运行 Engine；在尝试通过全局快捷键打开桌宠气泡时 macOS 进入锁屏，无法继续可视 UI 交互验证。因此 Host 启动为 executed，气泡/菜单操作本轮 blocked by locked screen。测试进程已正常关闭，隔离产物保留于 `.runtime/e2e-20261006.wSrhGf/` 供复核。

## 2026-10-06：修复 Qwen Response 早到竞态并完成真实回归

### 目标与前态

修复真实 Qwen Realtime 中 `response.created` 早于用户最终转写时，`VoiceService` 无法建立 `response_id → Interaction` 绑定的问题。修复前 UI 可以显示回答，但 Product Session 只保存 User Final，缺少 Assistant Final 与 `interaction.finalized`，因此该 Interaction 会在恢复时被误标为 `interrupted`。

### 实现

- `VoiceService` 增加有序的 pending user response 暂存；当 `user_final` 创建 Interaction 后，绑定最早尚未完成的用户 Response。
- `response.done` 会清理尚未绑定的 Response；取消或迟到事件不能串入下一轮 Interaction。
- Qwen 会话关闭时清空 Response 关联状态，不跨 Realtime 连接复用 Provider 临时 ID。
- 新增两项回归测试：真实 Provider 事件顺序，以及“取消的早到 Response 不得污染下一轮”。

### 执行与证据

最小回归测试在修复前稳定失败，仅得到：

```text
['interaction.started', 'message.final']
```

修复后使用真实 DashScope `qwen-audio-3.0-realtime-plus`、隔离目录和同一段 16 kHz 合成语音复验。Provider 实际顺序为：

```text
response.created
conversation.item.input_audio_transcription.completed
response.audio_transcript.done
response.done
```

Product Session 最终事件为：

```text
interaction.started(running)
message.final(user): 你好，请用一句简短的话介绍你自己。
message.final(assistant): 我是住在 Mac 桌面的 BoxAgent，能帮您操作电脑和应用。
interaction.finalized(succeeded)
```

隔离证据目录：`.runtime/qwen-lifecycle-fix-n79hmbyv/`。密钥仅由本地配置读取，未写入日志或文档。

```bash
.venv-pet/bin/python -m unittest discover -s tests -v
```

```text
Ran 113 tests in 3.810s
OK
```

直接使用 `.venv/` 执行全量测试会因该 MLX 环境未安装 `PyAudio` 和 `PyObjC/AppKit` 而在收集阶段失败；切换到项目定义的 macOS 宿主环境 `.venv-pet/` 后全量通过。这是环境边界，不是本次代码回归。

### 结论与边界

Phase 3C 的“最终转写、最终回答、Interaction 终态、barge-in/迟到隔离、重连恢复”核心链路现为 implemented、真实 verified。严格 playback receipt 仍未实现，不能把“模型已生成音频”解释为“用户已经完整听到”；该能力继续属于 Phase 3D Notification Outbox。

## 2026-10-06：真实桌宠 UI → DeepSeek/Codex → Calculator 全链路验收

### 目标与隔离

补齐此前未重测的桌宠 UI 与桌面操作链路。使用隔离目录 `.runtime/full-ui-e2e-20261006.rdZN0h/` 启动真实 AppKit 桌宠和独立 Engine，任务 Provider 为 `deepseek-flash`，目标为：

```text
打开 macOS 计算器，计算 314+159，并确认最终显示为 473。只操作计算器，不要修改其他内容。
```

### 执行路径

```text
真实 AppKit 对话窗口
→ 输入框与 SendButton.performClick_
→ EngineBridge / 独立 Engine 进程
→ Harness
→ Codex App Server
→ DeepSeek Responses Provider
→ Computer Use
→ macOS Calculator
→ Product Session Event Log
→ 桌宠完成态气泡
```

验收脚本在真实窗口中设置输入内容，并调用实际 `SendButton` 的 AppKit 点击动作，不直接调用 `submit_text` 后端接口。系统级坐标点击工具因当前调用进程没有 macOS Accessibility 权限而不可用，因此本轮验证覆盖控件 target/action、UI 状态投影和窗口渲染，不声称覆盖物理鼠标命中测试。

### 结果与独立核验

任务在独立 Engine PID `40842` 中执行，约 47 秒到达 `succeeded`，共记录 12 个步骤。Computer Use 最终读取到：

```text
上个表达式：314+159
编辑字段：473
```

任务结束后又通过独立 Computer Use 客户端读取 Calculator Accessibility Tree，结果仍为表达式 `314+159`、编辑字段 `473`，不是只采信 Agent 自报结果。

桌宠 UI 验收项全部通过：

- 对话窗口和桌宠窗口真实显示；
- 输入内容后发送按钮启用；
- AppKit 发送按钮成功提交；
- 运行中气泡显示用户目标、进度与停止入口；
- 完成气泡显示最终结果和实际用时；
- 输入框在受理后清空；
- 完成后气泡保持可见；
- Product Session 写入完整的 `interaction.started → User Final → Assistant Final → interaction.finalized(succeeded)`。

证据：

- `.runtime/full-ui-e2e-20261006.rdZN0h/data/full-ui-e2e/summary.json`
- `.runtime/full-ui-e2e-20261006.rdZN0h/data/full-ui-e2e/running-bubble.png`
- `.runtime/full-ui-e2e-20261006.rdZN0h/data/full-ui-e2e/completed-bubble.png`
- `.runtime/full-ui-e2e-20261006.rdZN0h/data/logs/tasks/bcdb4e406409/events.jsonl`

所有 BoxAgent、Engine、Codex App Server 测试进程均在验收后关闭；Calculator 保留最终结果供人工复核。该结果证明当前单 Session、单计算器任务的产品级主链可运行，但尚未覆盖语音入口与桌面任务在同一次场景中的串联、多应用任务集、物理鼠标命中或后台通知送达。

## 2026-10-06：建立 BoxAgent Skill 管理底座与 Runtime Allowlist

### 目标与前态

此前 Codex Runtime 会自动扫描 `$HOME/.agents/skills` 和内置 System Skills。真实桌面任务
的初始 Skill 列表包含大量与 BoxAgent 无关的全局 Skill，增加 Prompt/KV Cache 成本并带来
误触发风险。独立 `CODEX_HOME` 不能阻止对 `$HOME/.agents/skills` 的扫描。

### 实现

- 新增顶层 `skills/builtin/`，将官方 Skill 与 `assets/` 静态素材分离。
- 新增 `SkillService` 和文件仓储，支持用户 Skill 创建、更新、启停、删除与列举；状态保存到
  `<BOXAGENT_DATA_DIR>/skills/registry.json`，Skill 目录本身不因禁用而移动。
- Engine IPC 新增 `list_skills`、`create_skill`、`update_skill`、
  `set_skill_enabled` 和 `delete_skill`。
- `CodexSkillAdapter` 使用 `skills/extraRoots/set` 注册 BoxAgent 受管目录，随后通过
  `skills/list` 获取真实发现结果，并用 `skills/config/write` 禁用 allowlist 外的 Skill。
- Skill 内容或启用集合参与 Runtime signature；发生变化后创建新 Runtime Epoch。
- 文件层校验 Skill ID、防止路径越界和覆盖内置 Skill，写入采用临时文件加原子替换。
- Catalog 扫描只接受受管根目录下的真实一级目录与真实 `SKILL.md` 文件；忽略符号链接和
  非法 ID 的手工目录，避免 allowlist 意外跟随到目录外部。

### 执行与证据

```bash
.venv-pet/bin/python -m compileall -q boxagent tests
.venv-pet/bin/python -m unittest discover -s tests -v
git diff --check
```

```text
Ran 122 tests in 3.049s
OK
git diff --check: exit 0
```

使用临时 `CODEX_HOME` 启动真实 Codex App Server，不启动模型 Turn，执行 Skill 同步与
Computer Use 工具发现：

```text
skill_count=35
managed desktop-assistant enabled=true
external_enabled=[]
tool_count=10
```

### 结论与边界

Skill 控制面、持久化和 Codex 投影当时为 implemented，并通过确定性测试和真实 App Server
协议冒烟验证。当时尚无原生 Skill 管理窗口；该结论已被下一节 supersede。ZIP/Git
导入、依赖检查、版本更新和市场仍未实现；真实模型 Turn 是否只接收精简后的
Skill 元数据尚未通过 rollout 再次核对。

## 2026-10-06：完成 Skill 管理页、统一前台入口与持久通知闭环

### 目标与前态

本轮收口四个产品缺口：原生 Skill 管理页；文字/语音先经 Qwen 的统一
前台入口；任务终态的持久 Notification Outbox；以及“先回应 → 后台执行 →
继续聊天 → 完成后主动语音通知”的真实链路。

### 实现

- `ApplicationLifecycle.submit_text()` 在生产装配中交给 `VoiceService.submit_text()`；
  文字输入使用 `microphone=False` 建立 Qwen Realtime 连接。只有 Qwen 选择
  `run_task` 时才创建 Codex 执行器。
- `run_task` 只返回 `accepted`，不等待后台任务。Qwen 会话继续可用，用户可在
  Codex 执行时发起新的普通对话。
- `NotificationOutbox` 以 `session_id + interaction_id + task_id` 去重，原子保存到
  `<BOXAGENT_DATA_DIR>/notifications/outbox.json`，支持 `pending/delivering/delivered`、
  claim、ack、retry 和重启时将中断的 delivering 恢复为 pending。
- 任务终态在 Session Event Log commit 后进入 Outbox。Qwen 在线时等待用户和当前
  播报结束，再注入带 `[BoxAgent可信任务结果]` 标记的有界结果包；音频
  callback 首次进入 playing 后记录 `playback_started`。Realtime 离线时发出
  `notification.system_requested`，由 AppKit 宿主展示气泡/系统通知并回写回执。
- Qwen 的多个 `response.create` 改为按请求顺序保存 origin 队列，避免工具结果
  Response 和用户快速继续聊天的 Response 互相覆盖身份。
- 新增 `SkillManagerWindow`，从菜单栏/桌宠菜单打开；内置 Skill 只读但可启停，
  用户 Skill 可新建、编辑、启停和删除。所有操作通过 Engine IPC，不让 UI
  直接读写 Runtime 目录。

### 确定性测试和原生 UI 验收

```bash
.venv-pet/bin/python -m compileall -q boxagent tests scripts/check_pet_ui.py scripts/check_front_task_notification.py
.venv-pet/bin/python -m unittest discover -s tests -v
git diff --check
```

```text
Ran 128 tests in 3.559s
OK
git diff --check: exit 0
```

新增测试确认：普通文字聊天不创建 Codex Executor；后台任务期间可完成第二个
Qwen Interaction；终态 Outbox 只在 `playback_started` 后进入 delivered；进程在
delivering 阶段中断后，重启会恢复为 pending。

原生 AppKit 冒烟使用独立数据目录：

```bash
PYTHONPATH=. BOXAGENT_DATA_DIR=<isolated-dir> \
  .venv-pet/bin/python scripts/check_pet_ui.py
```

首次遗漏 `PYTHONPATH=.` 时在脚本导入阶段失败，报 `ModuleNotFoundError: boxagent`；修正命令后
40 项 UI 检查全部通过。检查曾暴露 Skill 页在深色模式下的白底白字问题，修复后
重新渲染确认 ID、名称、描述、正文与操作按钮可见。证据：

- `.runtime/ui-four-parts.lHEJ45/ui-check/summary.json`
- `.runtime/ui-four-parts.lHEJ45/ui-check/skill-manager.png`

### 真实 Qwen → DeepSeek/Codex → 完成通知闭环

使用新增的可重复脚本和独立数据目录：

```bash
PYTHONPATH=. .venv-pet/bin/python scripts/check_front_task_notification.py \
  --data-dir <isolated-dir>
```

第一次真实运行在 `.runtime/front-task-notification.WB3PVc/` 发现了第二个 Interaction
已标记 succeeded 但缺失 Assistant Final。原因是工具结果和快速继续聊天各自请求
`response.create`，单一 `next_response_origin` 被后来请求覆盖。改为 FIFO origin 队列并增加
回归测试后，在 `.runtime/front-task-notification.Beb8nX/` 复验成功：

| 节点 | 真实结果 |
|---|---|
| Qwen 路由 | 约 2.9 秒后调用 `run_task`，前台说“我开始处理这个任务，你可以继续聊天” |
| 执行中聊天 | 用户请求一句冷笑话，Qwen 语音回答并将 User/Assistant Final 完整写入同一 Session |
| DeepSeek/Codex | 约 24 秒完成 macOS 计算器 `21+21=42`，9 个工具步骤，无工具错误 |
| 独立可视核验 | 最后一帧截图明确显示表达式 `21+21` 和结果 `42` |
| 完成通知 | Outbox 先记录 voice delivering，约 1.3 秒后收到真实 `playback_started`，再记为 delivered |

证据：

- `.runtime/front-task-notification.Beb8nX/front-task-notification/summary.json`
- `.runtime/front-task-notification.Beb8nX/conversations/sessions/ses_4a119109a31243ac/events.jsonl`
- `.runtime/front-task-notification.Beb8nX/logs/tasks/c35f890b98a6/step-9-1.jpg`

### 结论与边界

四个核心部分现为 implemented，并通过确定性、AppKit 视觉与真实网络/桌面链路验证。
`playback_started` 证明播放设备已开始输出，不能证明用户听完全句。macOS 系统通知
目前只能记录“已提交给 `NSUserNotificationCenter`”，本轮未验证通知中心实际展示。
自适应 `auto` 通知、媒体 ducking、Session 点击跳转、ZIP/Git Skill 导入、依赖检查和
版本升级仍为后续项。本轮未 commit、push、分享或修改远端权限。

## 2026-10-06：迁移 Codex 原生会话历史与 Warm Thread 增量同步

### 目标与前态

此前 Harness 会把 `conversation_history` / `conversation_delta` 序列化为 fenced JSON，
再与最新目标一起放进 `turn/start`。这种方式让历史看起来像当前 User Prompt 的一段数据，
Codex 无法把它作为标准 user/assistant 对话轨迹管理和 compact。本轮迁移到 App Server 原生
历史协议：

```text
thread/start 或 thread/resume
→ thread/inject_items(native user/assistant messages)
→ turn/start(latest query + optional evidence)
```

### 实现

- `RuntimeRequest` 使用 `history`、`history_delta` 和 `evidence_context`，删除
  `resume_context` / `context_delta`。
- Harness 将 Product Session 的 Final Message 投影为 provider-neutral `RuntimeMessage`；
  只接收 `user` / `assistant`，保留 event sequence、event ID 与来源。
- Codex 新 Thread 注入预算内完整历史；Warm/Resumed Thread 只注入
  `context_cursor` 后的增量。User 映射为 `input_text`，Assistant 映射为
  `output_text`。
- `turn/start` 不再携带历史 JSON，只发送最新目标；长期 Memory/Perception 仍作为
  有来源的 evidence fence，不能伪装成历史消息。
- 删除不再使用的 Resume/Delta Packet builder，新增
  `scripts/check_codex_native_history.py` 作为真实冷/暖 Thread 回归入口。

### 确定性验证

```bash
git diff --check
.venv-pet/bin/python -m compileall -q \
  boxagent tests scripts/check_front_task_notification.py \
  scripts/check_codex_native_history.py
.venv-pet/bin/python -m unittest discover -s tests -q
```

```text
Ran 130 tests in 2.656s
OK
git diff --check: exit 0
```

直接使用系统 Python 3.9 会因 `str | None`、`StrEnum` 和缺少 PyAudio/AppKit 在测试收集
阶段失败；使用项目定义的 `.venv-pet` 后全量通过。该失败属于错误解释器/环境，不是迁移
回归。

### 真实 DeepSeek 冷/暖 Thread 回归

先运行完整 Qwen → DeepSeek/Codex → 语音通知链路。App Server 真实收到
`thread/inject_items`，Codex rollout 中依次出现两条 Qwen 原生消息和独立的最新计算器
请求；Computer Use 实际完成 `21+21=42`。该次模型最终输出为自然语言而非 JSON，导致
严格 Result Policy 标记 `invalid_result`，但失败通知仍收到真实 `playback_started`。
此结果证明原生历史和通知协议生效，不把该次任务终态记为成功。

随后运行专用连续任务：

```bash
PYTHONPATH=. .venv-pet/bin/python scripts/check_codex_native_history.py \
  --data-dir .runtime/native-history-warm.gruTJ1 \
  --model deepseek-flash
```

```text
status=succeeded
same_process=true
same_thread=true
first:  thread_state=started, injected_sequences=2..3, count=2
second: thread_state=reused,  injected_sequences=10..11, count=2
```

Codex rollout 的消息顺序为：Qwen User → Qwen Assistant → 第一条最新任务 → Codex
最终结果 → 新增 Qwen User → 新增 Qwen Assistant → 第二条最新任务 → Codex 最终结果。
第二条任务正确使用增量历史中的临时代号“海盐”，并只读 Calculator 后返回结构化成功结果。

证据：

- `.runtime/native-history-warm.gruTJ1/native-history/summary.json`
- `.runtime/native-history-warm.gruTJ1/runtimes/codex-home/sessions/2026/10/06/rollout-2026-10-06T15-25-51-01a1101a-c269-7781-85c2-38168ac7357b.jsonl`
- `.runtime/native-history-warm.gruTJ1/logs/tasks/c9dbe0c590e2/events.jsonl`
- `.runtime/native-history-warm.gruTJ1/logs/tasks/d9c9675c2a96/events.jsonl`

### 结论与边界

Codex 原生历史迁移现为 implemented、真实 verified。同一 Product Session 的短期历史由
Codex Thread 原生持有并参与 compact；BoxAgent 只同步该 Thread 尚未看到的跨 Runtime
Final Message。长期记忆仍是跨 Session、结构化、可更正删除的独立 Evidence，不等于历史
重放。Summary Checkpoint、Session 切换 UI 和 Phase 4 自动记忆提取仍未完成。本轮未
commit、push、分享或修改远端权限。

## 2026-10-06：固定 Qwen → Codex 的原始 Query 边界

Qwen 此前通过 `run_task(goal=...)` 生成委托参数。提示词虽然要求完整保留目标，但模型生成
参数不能保证与用户原话逐字一致。本轮将 Product Session 中已落盘的 User Final 设为唯一
权威请求：Qwen 只决定是否调用 `run_task()`，Harness 从该工具调用所绑定的
`InteractionContext.user_event.content` 读取原文。仅对没有 Product Interaction 的测试或
内部直接调用保留 `goal` 参数 fallback。

Runtime 合同中的 `RuntimeRequest.goal` 同步改名为 `query`。它最终进入 Codex App Server
的 `turn/start.input`，只是本轮普通 User Query，并非 Codex 的特殊 Goal 配置。历史继续通过
`thread/inject_items` 单独注入。

新增回归让 Qwen 故意传入“Qwen 改写后的内容”，并确认 `ExecutionService` 实际执行的仍是用户原文
“打开音乐”。验证：

```text
Ran 130 tests in 2.879s
OK
git diff --check: exit 0
```

本轮未重新执行真实网络/桌面任务；变更由 Product Interaction 回归和全量自动化测试验证。
未 commit、push、分享或修改远端权限。

## 2026-10-06：Qwen 迁移为原生会话历史注入

之前 Codex 已通过 `thread/inject_items` 接收 Product Session 的原生
user/assistant 历史，但 Qwen 重连时仍将 `conversation_history` 序列化为 JSON，
追加到 `session.update.instructions`。这会混淆稳定策略和会话消息，也不利于
Realtime Runtime 自身管理上下文。

本轮将 Qwen 链路迁移为：

```text
session.update(稳定交互策略 + SOUL + tools)
conversation.item.create(预算内历史 user/assistant messages)
conversation.item.create(当前 user query)
response.create
```

`RuntimeContextProjector.runtime_messages()` 现在是 Qwen 和 Codex 共享的 provider-neutral
投影边界；Qwen Infrastructure Adapter 负责转成 Realtime item，Codex Infrastructure Adapter 负责转成
App Server `thread/inject_items`。Persona 也在 Harness/Bootstrap 边界编译后进入
Qwen 的稳定 Instructions，不与历史消息混合。

删除固定 4,000 字符的 Qwen 恢复包，改为可配置的
`BOXAGENT_QWEN_HISTORY_CHARS` 和 `BOXAGENT_CODEX_HISTORY_CHARS`，默认各 24,000
字符。这仍是 V0 保护线，后续需要按 Provider tokenizer 升级为 token 预算。

验证：

```text
131 passed
真实 DashScope Qwen Realtime：注入“我喜欢爵士乐”及 Assistant 历史后，
当前请求“我刚才说我喜欢什么？”返回“爵士乐”。
```

本轮没有重新执行真实 Computer Use 桌面任务；验证范围是 Qwen 真实网络协议、
Context 投影和全量自动化测试。未 commit、push、分享或修改远端权限。

## 2026-10-06：接入动态 Environment Context

### 目标与参考

之前 Harness 只能投影 Product Session 历史和预留的 Memory Evidence，模型无法可靠获知当前时间、时区和设备基础信息。本轮阅读 OpenMira `ChatContext`、`ProcessorMeta`、`EnvProcessor` 和 Prompt Processor，采用其“强类型上下文先采集、再按 Runtime 投影”的原则；没有照搬将所有信息写入进程环境变量的实现。

### 实现

- 新增 `domain/environment/models.py` 和 `contracts.py`，定义 `EnvironmentContext` 与 `EnvironmentProvider`。
- 新增 `infrastructure/environment/local_system.py`，仅采集带时区 RFC3339 时间、中文周几和 IANA 时区。评审后主动移除 locale、OS/版本、设备类型和架构，避免把低价值宿主元数据带入每轮上下文。hostname、用户名、序列号、IP、位置、截图和前台窗口也不采集。
- `HarnessInput` 得到强类型 `environment`；`RuntimeContextProjector` 将其编译为与历史、记忆分离的可信 Evidence。
- Codex 在每次 Runtime Request 编译前采集，并通过现有 `evidence_context` 边界在 `turn/start` 中传入；Qwen 文字转在 user item 前采集，语音转在 `speech_started` 后、Realtime 生成本轮 user item 前采集。
- Environment 不写入 Codex `developerInstructions` 或 Qwen `session.update.instructions`，以保持稳定前缀和 KV Cache。采集失败时写 Trace 并降级为空，不阻断用户转。

### 验证

首次直接使用 `.venv-pet/bin/python -m pytest` 时返回 `No module named pytest`，这表明宿主 venv 不应被假定包含测试工具。改用临时注入 pytest 的仓库标准命令：

```bash
uv run --python .venv-pet/bin/python --with pytest python -m pytest -q
```

```text
139 passed in 3.18s
```

确定性测试覆盖：时间/时区/周几格式、无关和敏感字段不存在、Environment 不进入稳定 Instructions 或改写当前 Query、TaskExecutor 每轮采集、Qwen 文字/语音 item 顺序，以及采集失败降级。本轮没有调用真实 Qwen/DeepSeek 网络模型，因此状态是 `implemented, tested`，不声称真实 Provider 协议已重新验证。未 commit、push、分享或修改远端权限。

## 2026-10-06：完成 Kratos/DDD 风格物理目录重构

### 目标与前态

前一版虽然已经拆出 Harness、Runtime、Feature、Adapter 和 UI，但顶层目录仍混合了
“业务能力”“技术实现”和“交付界面”三种分类方式，且 `AgentRuntimeRegistry` 反向导入
Codex 具体实现。用户确认采用更接近 Kratos 的职责约定：Domain 内的 `models.py` 保存
数据结构，`contracts.py` 定义所需能力，`service.py` 注入 Contract 并实现用例；
Infrastructure 实现 Contract，Interfaces 调用 Application/Service，Bootstrap 负责装配。

### 实现

- `features/` 迁为 `domain/`，并将 `task`、`voice`、`skills` 分别改名为
  `execution`、`interaction`、`skill`，名称描述业务语义而不是入口形态。
- `harness/` 与 provider-neutral Runtime 合同统一收进 `agent/`；Codex、Qwen、Jev、
  PyAudio、MLX 与 JSONL Repository 全部迁入 `infrastructure/`。
- AppKit、Unix Socket Client/Server/Supervisor 迁入 `interfaces/macos/` 与
  `interfaces/engine/`；进程入口独立为 `entrypoints/desktop.py` 和
  `entrypoints/engine.py`。
- `bootstrap/desktop.py` 和 `bootstrap/engine.py` 成为两个进程唯一的生产装配点；
  `application/assistant.py` 持有跨 Domain 用例协调和 Engine 生命周期。
- `AgentRuntimeRegistry` 改为接收 Bootstrap 注入的 Runtime 工厂，不再从 Agent 层
  反向导入 `infrastructure.runtimes.codex`。
- 修正迁移后宠物资源根目录少退两级的问题；修正 Engine Supervisor 启动模块为
  `python -m boxagent.entrypoints.engine`；热加载监听改为新目录。
- 删除旧 Python 源入口，不提供 import compatibility façade。架构门禁同步改为检查
  新目录存在性、层间依赖方向、生产构造位置、子进程边界和薄入口。

### 验证

```bash
uv run --python .venv-pet/bin/python --with pytest python -m pytest -q
python3 -m compileall -q boxagent tests scripts
git diff --check
```

```text
133 passed in 4.25s
compileall: exit 0
git diff --check: exit 0
```

真实进程冒烟从公开入口启动独立 Engine，连接 Unix Socket 后依次调用
`health`、`state`、`shutdown`：

```text
health.status=ready
protocol_version=1
state.task=idle
shutdown.status=stopping
exit_code=0
engine.ready event received=true
```

原生 AppKit 替身验收使用隔离的临时数据目录执行 `scripts/check_pet_ui.py`，40 项检查
全部通过，覆盖输入、任务状态、浅色/深色、记忆看板和 Skill 管理页。第一次进程冒烟在
收到 `shutdown` 后先等待进程、后关闭 Client，因连接仍存活而超时；按真实 Host 的关闭顺序
先关闭 Client 再等待进程后通过。这是验收脚本顺序问题，没有修改生产关闭协议。

### 结论与边界

新目录结构现为 implemented、verified，现有功能没有因物理迁移发生自动化或原生 UI
回归。未在本轮重新调用 Qwen/DeepSeek 网络模型或执行真实 Computer Use 动作；这些能力的
最近真实证据仍是前述连续对话、原生历史和通知闭环记录。本轮未 commit、push、分享或修改远端权限。

## 2026-10-06：核对 OpenMira 的 Session、Compact 与轨迹持久化

### 目标

判断 OpenMira 中“一个用户 Session 下出现多段上下文”的真实机制，避免 BoxAgent 因误读
轨迹展示而自行实现一套质量更弱的压缩算法。

### 源码证据

- OpenMira 使用产品 `ThreadID` 固定工作目录 `/home/mira/.session/{thread_id}`，并从
  `query_uuid_map.jsonl` 找到最后一个 Claude Runtime `session_id`，通过 `resume` 继续原生会话。
- 非首轮请求设置 `continue_conversation=true`；Claude 的 replay 消息只用于恢复和保存
  `run_id -> query_uuid -> raw session_id` 映射，不重新拼装整段历史 Prompt。
- Runtime 环境设置 `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=75`；若仍遇到 token limit，Harness
  才发送 `/compact Summarize...`，等待 Runtime 完成后重试原请求。
- Claude Runtime 自己把对话、compact 产物和后续消息写入 project 下的原生 JSONL；OpenMira
  额外维护的是查询映射、迁移、rewind/clear 和宿主挂载，不存在独立的业务层 `Segment` 模型。

关键代码：

- `/Users/bytedance/Documents/mira_agent/open_mira/mira_harness/internal/agent_runtime/claude/launch_options.go`
- `/Users/bytedance/Documents/mira_agent/open_mira/mira_harness/internal/agent_runtime/claude/retry/runner.go`
- `/Users/bytedance/Documents/mira_agent/open_mira/mira_harness/internal/agent_runtime/claude/runtime.go`
- `/Users/bytedance/Documents/mira_agent/open_mira/mira_harness/internal/agent_control/context/mgr_claude_repo.go`

### 解释与决策

用户看到的多个“segment”更准确地说是同一产品 Session 中由 Runtime compact 边界形成的
上下文阶段，或并发 fork 时产生的多个原生 Runtime Session；它不是 OpenMira 自己发明的
摘要算法和独立 Segment 数据库。

BoxAgent 可以采用相同原则：

1. Codex 路径直接使用 App Server 的原生持久 Thread 与 `thread/compact/start`，监听
   `contextCompaction` / `thread/compacted`，只在 Product Event Log 中记录边界和引用，不复制
   或重新生成 Codex 的 compact 内容。
2. Qwen Realtime 当前没有等价的可恢复 compact 接口，因此不能假装与 Codex 一样；它需要在
  连接轮换时使用 BoxAgent Event Log 恢复近期原生消息，未来再评估模型生成 Checkpoint，而不是
  手写启发式摘要。
3. Jev-Mem 不属于 Agent Runtime。`domain/memory` 应只保存记忆模型、策略和 Contracts；
   Jev worker 继续作为 `infrastructure/memory` 的实现，由 Bootstrap 随 Engine 启动；自动提取、
   重试和 cursor 属于 Application/后台工作流。

### 当前边界

上述结论已通过 OpenMira 本地源码和 OpenAI App Server 官方协议核对；本轮只完成架构可行性
判断，没有修改 BoxAgent 生产代码，也没有执行真实 compact 或长期记忆自动提取。

## 2026-10-06：实现跨 Runtime Checkpoint 与自动长期记忆闭环

### 决策

Codex 任务 Thread 继续使用原生 compact。Qwen 没有等价的可恢复 compact API，因此产品层
保存可移植 Checkpoint，但不读取 Codex 私有 rollout 作为主路径：

1. 独立 Codex ephemeral Thread 使用 `outputSchema` 返回结构化 Checkpoint；
2. Product Session 保存 `ContextCheckpoint + RuntimeContextSegment + source hash`；
3. Qwen 重连按 Stable Profile、Checkpoint、Checkpoint 后 Final Message 的顺序恢复；
4. 原生 `compacted.payload.message` 只保留为诊断线索，不形成版本耦合。

长期记忆不属于 Agent Runtime。实现落点为：Domain 定义候选、Canonical Memory、Extraction
Job 与准入策略；Application 编排异步提取和 Context 投影；Infrastructure 提供本地 JSONL
Ledger、Codex 结构化 Extractor 与 Jev Worker；Bootstrap 统一生命周期。

### 实现证据

- Session 目录新增 `context.jsonl`，同一次落盘追加闭合 Segment 和 Checkpoint；Checkpoint
  带 provider/model、覆盖 cursor 和 SHA-256 source hash。
- `<BOXAGENT_DATA_DIR>/memory/ledger/` 保存追加事件与原子 `snapshot.json`；
  `memory/extraction/jobs.jsonl` 保存 pending/running/completed/skipped/failed 状态变化。
- `interaction.finalized` 只等待本地 durable enqueue，模型提取和 Jev 建图在后台执行。
- Extractor 输入中的凭据先确定性脱敏；候选还会经过 subject、类型、稳定性、敏感度、置信度、
  evidence event/quote 和精确重复检查。
- Qwen 只注入 normal 且 active 的稳定画像；Codex Memory Evidence 作为当前 Turn 的 fenced
  data 注入，不能改变 Developer Instructions、工具权限或安全规则。

真实 DeepSeek Checkpoint 冒烟使用虚构对话，5.7 秒返回 `summary/user_facts/decisions/open_loops`
四个字段，正确保留“喜欢爵士乐”“回答简洁”和后续选歌事项。隔离临时目录中的真实自动记忆
链路执行结果为：

```text
provider=deepseek
model=deepseek-flash
job_status=completed
candidate_count=2
active=2
pending_review=0
rejected=0
index_failed=0
profile_injected=true
Jev recall returned both canonical preferences
```

该全链路约 61 秒，主要耗时是 Jev 首次冷启动与建图；它证明后台链路可用，不代表前台可同步
等待。因此生产设计继续坚持 durable enqueue 后立即返回，Jev 预热另行优化。

最终本地验证：

```text
.venv-pet/bin/python -m unittest discover -s tests -q
Ran 156 tests in 3.726s — OK

.venv-pet/bin/python -m compileall -q boxagent scripts tests
exit 0

git diff --check
exit 0

isolated create_application start/close
bootstrap_start_close=ok
session_created=ok
memory_ledger_created=ok
```

### 当前边界

截至该阶段，已实现自动稳定事实写入、显式记忆进入 Canonical Ledger、Jev 派生索引、Stable
Profile 和 Codex Evidence 注入；语义冲突更新、待确认 UI 与指数退避当时尚未实现，已由下一条
实践记录补齐。本阶段没有 commit、push、分享或修改远端权限。

## 2026-10-06：完成长期记忆产品闭环与真实 E2E

### 目标与前态

前一阶段已经打通“Interaction 完成 → DeepSeek 候选 → Canonical Ledger → Jev”，但语义更正、
待确认操作、运行期失败恢复、Canonical 看板投影和低延迟显式写入仍不完整。本轮目标是让所有
入口走同一 `MemoryService` 状态机，并在真实 Provider 上验证，而不是只证明类和文件存在。

### 实现

- `MemoryCandidate` 增加受格式约束的 `canonical_slot`；同一槽的新事实会生成新 Canonical ID，
  旧记录转为 `superseded`，保留 append-only revision、`supersedes_revision` 和来源 event lineage。
- `pending_review` 增加 approve/reject Application API、Engine JSONL IPC 与 AppKit 按钮；批准后
  才进入 Jev，拒绝后不会进入任何 Runtime Context。
- Extraction Job 增加 `retry_wait/next_retry_at` 与指数退避；Jev `index_failed` 具有独立重试状态，
  Engine 重启会从 Canonical Snapshot 恢复未完成索引。
- 显式 `remember_memory` 改为 Canonical durable commit 后立即返回，再由后台索引；真实 Jev
  测得前台返回 0.026 秒，随后状态从 `active/pending` 变为 `active/indexed`。
- Stable Profile 原子写入 `<BOXAGENT_DATA_DIR>/memory/profiles/stable-profile.json`；删除先写
  Canonical tombstone 并刷新画像，再清理 Jev，Qwen 新连接、Codex 和本地 fallback 均不再可见。
- 记忆看板以 Canonical Ledger 为主数据源，展示 status、kind、revision、slot、来源和索引状态；
  Jev 仅补充可映射的一跳关系。

### 确定性验证

```text
uv run --script scripts/pet.py --check
Ran 164 tests in 7.223s
OK
```

新增回归覆盖：同槽更正与 lineage、待确认批准、显式 durable enqueue、提取失败持久退避、
索引失败独立重试、Stable Profile 原子更新与删除、Engine 审核 IPC。该结果验证确定性合同，
不替代真实模型和真实 Jev。

### 真实 DeepSeek + Jev E2E

执行：

```text
BOXAGENT_TASK_PROVIDER=deepseek BOXAGENT_TASK_MODEL=deepseek-flash \
BOXAGENT_JEV_MEM_BACKEND=jev \
.venv-pet/bin/python scripts/check_memory_e2e.py
```

隔离临时目录中得到：

```text
automatic_extraction=passed
cross_session_recall=passed
semantic_correction=passed
pending_review_approval=passed
secret_rejection=passed
safe_delete=passed
dashboard_projection=passed
job_statuses=[completed, completed]
memory_statuses={deleted: 1, superseded: 1, active: 2}
```

这条链路使用真实 `deepseek-flash` structured turn 和真实 Jev，而不是测试替身；临时目录在命令
完成后清理，没有污染产品数据。一次通过不能证明大规模自动记忆 precision 或长期漂移质量。

### Codex Runtime 与桌面链路复核

真实 DeepSeek/Codex 两轮任务继续复用同一 App Server 进程和 Thread：

```text
same_thread=true
same_process=true
first thread_state=started, injected_count=2
second thread_state=reused, injected_count=2
```

另一次真实任务编译得到 `memory_evidence_count=1`、`evidence_characters=284`、Runtime 进程存活，
证明 Canonical/Jev 召回已经进入 Codex Harness。本机验收当时处于锁屏状态，Computer Use 对
计算器观察返回 `blocked`，并明确报告无法访问界面；这验证了失败闭环和不虚构成功，但不构成
真实鼠标点击成功验收。解锁后的桌宠按钮物理点击仍需单独人工复核。

### 当前边界

Phase 4A–4C 已实现并通过确定性与真实链路验证。Phase 4D 当前只有基础案例，尚未建立规模化
中文质量集、precision/duplicate/p95 指标和跨版本长期漂移报告。

最终审查执行了 164 项测试、`compileall`、`git diff --cached --check`、161 个 staged 文件的
凭据字面量扫描和大文件扫描，均通过；真实 `.env.local` 保持 Git ignored。实现提交为
`6b5d2de refactor: rebuild agent architecture and memory system`。随后执行
`git push -u origin zl_dev`，GitHub 返回当前账号 `LeonCheung033` 对
`kono-dada/BoxAgent` 没有写权限（HTTP 403）；HTTPS 与 SSH 均解析为同一账号，且该账号下不存在
可直接推送的 `BoxAgent` fork。本轮没有擅自创建 fork、修改远端或权限，提交已安全保留在本地
`zl_dev` 分支，推送需仓库授权或用户指定可写远端。

## 2026-10-07：真实连续会话、跨 Session 记忆与后台通知验收

### 验收范围与边界

复用唯一一份桌宠进程，以 `deepseek-flash` 作为 Codex App Server 的模型 Provider；文本通过
桌宠正在使用的 Unix Socket API 进入同一 Engine，桌宠窗口同步消费真实事件。由于开发态
Python/AppKit Accessory 进程没有 Bundle ID，Computer Use 无法绑定其输入框，因此本轮没有声称
覆盖“物理鼠标点击桌宠输入框”；但后台任务确实通过 BoxAgent Computer Use 操作了系统计算器，
并另外用 macOS 可访问性树核对最终界面，不是脚本伪造结果。

### 真实链路结果

1. 普通对话输入“我喜欢乌龙茶，而且希望回答简洁”，约 4.2 秒开始返回并最终回复“我记住了”。
   Final User/Assistant Message 与 `interaction.finalized(succeeded)` 顺序正确。
2. 自动记忆 Job 在用户消息提交后立即进入 pending/running，约 3 秒完成 Jev admission。
3. 新建 Product Session 后询问饮品和回答风格，约 4.2 秒返回“你喜欢喝乌龙茶，希望我回答简洁”，
   证明跨 Session L2 召回已进入 Qwen Context。
4. 提交“计算 21+21”后约 5.3 秒完成前台委托；后台执行期间第二条聊天约 3.7 秒回复，没有被
   Codex 阻塞。任务约 34 秒完成，通知按 `pending → voice playback → delivered` 送达。
5. 计算器可访问性树显示上个表达式 `21+21`、最终值 `42`；第二轮 `7×6` 同样得到 `42`。
6. 会话投影保留最近 30 个 Interaction，并按事件 sequence 展示。本次真实历史顺序为：任务请求、
   前台接单、并行聊天请求、聊天回复、Codex 最终结果、任务终态。

### 验收发现与修正

- 同一个 Final User Message 可能同时走自动 ingestion 和 Qwen `remember_memory`，此前会产生两个
  Jev 节点。Jev Worker 现在以 `source_event_id/source_event_ids` 做 provenance 幂等；显式路径
  命中已有节点时提升其 explicit/source 元数据并复用原节点。真实复验中同一 event 只剩 1 个节点。
- Qwen 用一句自然语言播报后台完成通知时，通知 transcript 此前还会覆盖 `assistant_text`，导致面板
  同时展示 Codex 结果和一条近义改写。Realtime 现在按 response origin 隔离 notification transcript：
  音频仍播放、回执仍持久化，但不再写入可见聊天状态，也不会冒充 Product Session 消息。
- `.env.local` 仅存在 DeepSeek Key 并不会选择 DeepSeek；未配置 `BOXAGENT_TASK_PROVIDER` 时默认仍为
  `codex/gpt-5.6-luna`。本次通过显式启动参数验证 DS 路径，正式 Onboarding 需要把 Provider 选择
  明确展示给用户。
- Engine 实时事件流发布 `conversation.updated` 而不直接广播 `interaction.finalized`；外部集成若只等
  原始终态事件会超时，应像当前产品一样从 Session Event Store 读取终态。该点未在本轮改协议。

### 回归结果

```text
uv run --with pytest python -m pytest -q
174 passed in 6.31s

真实显式记忆复验
matching_memory_count=1
source=voice_explicit

真实任务通知复验
events_after_notification_pending=[notification.pending, voice.playback, notification.delivered]
assistant_text_events_after_pending=[]
```

本轮没有 commit 或 push。真实测试向本地 `.runtime/pet/` 写入了会话、任务、通知和 Jev 测试记忆；
这些目录被 Git 忽略，不会进入仓库。

## 2026-10-07：修复 Qwen 假接单并复盘音乐任务收口延迟

### Qwen 路由缺陷

真实文字请求“打开 macOS 音乐 App，继续播放当前歌曲，并确认播放进度确实发生变化”曾只得到
“我开始处理啦，你可以继续聊天”，随后 Interaction 被错误地以 `succeeded` 封口；没有
`run_task`、`task.accepted` 或 Codex 任务。根因是前台只用“本轮是否包含 Function Call”决定直答
终态，没有约束执行承诺必须对应真实委托。

已实现两层兼容：

- Qwen 指令明确要求执行承诺与 `run_task` 必须出现在同一个 response。
- 若 Provider 仍输出肯定的执行承诺但遗漏 Function Call，Realtime Adapter 将该承诺视为 Qwen
  已完成路由决策，直接把当前 Product Interaction 的原始 User Final 委托给后台；不会生成或改写
  `goal`。同时从 `response.done.output` 恢复可能缺失增量事件的 Function Call。

确定性回归：

```text
uv run --with pytest python -m pytest -q tests/test_runtime.py tests/test_conversation.py
58 passed in 1.06s
```

### 真实音乐任务轨迹

修复后复用桌宠 Engine 提交同一请求，约 4 秒获得前台接单，后台任务
`9044224b1c7b` 成功创建。动作与收口时间不是一回事：

| 时间 | 真实行为 |
|---|---|
| 5.4 秒 | 首次读取 Music，发现《春河》暂停在 5:42/5:49 |
| 10.8 秒 | 点击播放；核心动作已经完成 |
| 27.2 秒 | 再次观察，歌曲自然切到《小帆船》，按钮为“暂停”，表示正在播放 |
| 46.9–84.7 秒 | 多次读取到相同的可访问性滑块值 `0:00`；该值没有随真实播放刷新 |
| 96.3 秒 | 模型误判播放卡住，点击按钮，反而暂停 |
| 105.8 秒 | 识别误操作并再次点击恢复播放 |
| 132.3 秒 | 一次 ScreenCaptureKit `-3811` 瞬时失败，随后重试成功 |
| 181.5 秒 | 第十次观察；仍在播放且进度继续变化 |
| 196.0 秒 | Runtime 最终收口并结束任务 |

独立只读 AppleScript 复核时，Music 为 `playing`，当前曲目《回家的路》，进度从约 40 秒继续推进到
104 秒。由此可确认主要延迟不是启动应用或点击播放，而是：Music 可访问性树的
`isPlaying=false` 与“暂停”按钮语义冲突、播放滑块值长时间陈旧、DeepSeek 在累计的大型 UI
Observation 上多次推理，以及一次截图服务失败。当前行为属于“动作约 11 秒完成，验证循环约
185 秒后才收口”。

本轮还观察到：`run_task` 的 `accepted` 工具回传可能被 Qwen 表述成类似完成结果的文字，而后台
仍在运行。这是独立的前台状态语义缺陷，尚未在本条记录中标为已修复。

### 将最短路径沉淀为完整的 Music 内置 Skill

从轨迹看，步骤 3 已同时具备“播放按钮为‘暂停’”和“曲目从《春河》切换到《小帆船》”两个强证据，所以最短可靠路径应在约 27 秒、3 次工具调用时结束，而不是执行到 196 秒。以下非显然规则现统一归入 `skills/builtin/macos-music/SKILL.md`：

- `播放` / `Play` 是按下后将执行的动作，表示当前暂停；`暂停` / `Pause` 表示当前正在播放；
- `Music.miniPlayer.contentView[isPlaying=false]` 和 slider 都可能滞后，不能覆盖按钮语义、可见图标和曲目切换；
- 曲目切换本身就是“播放进度确实推进”的证据，不必等新曲 slider 刷新；
- 简单播放任务最多两次后验证，观察错误最多重试一次；成功后禁止再点播放/暂停来“测试”界面字段。

随后将窄范围的 `macos-music-playback` 收敛为 `skills/builtin/macos-music/SKILL.md`。除播放、暂停和有限验证外，新增上一首、下一首、歌曲/歌手/专辑/歌单搜索与播放、播放队列、随机/循环、进度、Music 内音量、歌词和队列面板等操作。上一首特别处理 Music 的双重语义：第一次点击可能只是回到当前歌曲开头，只有在标题未变且进度归零后才允许再点一次。搜索明确区分全局 Search 和仅过滤当前页面的 `filterField`；所有状态变更继续遵守“一次动作、一次验证”和最多两次后观察的边界。

最终验证：`skill-creator/scripts/quick_validate.py` 返回 `Skill is valid!`；BoxAgent `SkillFileRepository` 扫描到 `macos-music`，`source=builtin`、`enabled=true`，旧 `macos-music-playback` 不再存在；全量回归为 `180 passed in 4.92s`，`git diff --check` 通过。这证明 Skill 已进入产品的自动发现和 allowlist 边界；尚未用真实 Music 对每一种会改变播放状态的操作逐项执行回归。

本轮没有 commit 或 push。

## 2026-10-07：接入对话式 Skill Authoring 与宿主确认安装

### 目标与安全边界

参考 OpenMira 的 `find_skill → skill_write → 服务端校验/部署 → Runtime 重新发现` 链路，
本轮让 Qwen 可以从对话中搜索当前 Skill、请求生成草稿，并在用户明确授权后安装。第一阶段只接受
instruction-only Skill，不开放脚本、依赖安装或模型直接文件写入。

Skill 内容由独立 Codex structured turn 生成。该 Thread 固定使用 `sandbox=read-only`、
`dynamicTools=[]`，不能调用 Computer Use、Shell 或文件工具；返回值必须符合 Skill Draft JSON
Schema。真正的写入由宿主 `SkillService` 完成，继续沿用路径越界保护、内置 Skill 防覆盖、长度校验、
临时文件和原子替换。

### 实现链路

- Qwen 新增 `find_skill`、`prepare_skill`、`install_skill_draft` 三个工具。纯 Skill 管理不再错误转交
  `run_task`。
- `prepare_skill` 使用当前 Interaction 的原始 User Final，不接受模型改写后的请求作为真相；输入还
  包含最近完成任务的有界脱敏轨迹和当前 Skill 元数据。
- 草稿持久化到 `<BOXAGENT_DATA_DIR>/skills/.drafts/`，带 Session、Interaction、Task provenance；
  跨 Session 安装被拒绝，24 小时后过期，已安装草稿不可重复使用。
- 创建、安装、更新或优化等明确用户原话可以授权落盘；否则工具返回
  `confirmation_required`。内置 Skill 只能由应用版本升级，不能被对话覆盖。
- 安装成功后调用现有 Runtime Skill 同步；Codex App Server `forceReload` 后按新 Skill signature
  使用新的 Runtime 配置。
- 任务轨迹读取只保留 action、tool result、最终结果等相关事件，过滤 heartbeat，限制总字符数并
  复用 Secret/Image redaction。

### 验证

```text
uv run --with pytest python -m pytest -q
186 passed in 5.14s

真实 DeepSeek/Codex Skill Authoring 冒烟
preview_status=preview
action=create
skill_id=foreground-app-readonly-check
install_status=installed
manifest_exists=true

git diff --check
passed
```

真实冒烟使用临时 Skill、Draft 与 Codex Home 目录，结束后自动清理，没有改动正式用户 Skill。
该测试验证了真实模型结构化生成和宿主安装边界，没有操作桌面。第三方市场、ZIP/Git 导入以及可执行
脚本 Skill 仍未实现；后者必须等待独立 SkillRunner/Capability Broker 隔离。

## 2026-10-07：将 Skill 草稿生成改为可恢复的后台工作流

### 真实故障与结论

Session `ses_3401ae6b951d4804` 中，“沉淀刚刚的知乎找文章操作”并不是普通聊天慢，也不是
Jev-Mem 召回慢。原链路把独立 Codex Structured Turn 放在 Qwen 的同步工具调用内：

```text
Qwen 判断并调用 prepare_skill
→ 前台同步等待 Codex 读取任务轨迹并生成完整 Skill
→ 工具结果返回 Qwen
→ Qwen 才生成用户可见回复
```

从持久化 Event Log 复盘得到：第一条泛化请求约 22.9 秒出现首个回复、25.4 秒完成；明确指定
知乎轨迹后约 69.1 秒才出现首个回复、71.5 秒完成。草稿其实已经成功保存为
`skills/.drafts/skd_8a09d2cec4094e18.json`，但待确认草稿 ID 只存在于 Qwen 工具结果上下文中。
草稿生成后 Engine 热重载，新的 Realtime 连接无法从 Product Session Final Messages 恢复该工具结果，
因此后续“安装”传入了无效 ID，“继续”又错误回到重新判断轨迹的模型链路。

### 实现

- `prepare_skill` 现在只创建持久化 `preparing` 草稿并启动后台 Job，立即返回 `accepted + draft_id`；
  Qwen 不再等待 Codex 完整生成后才回复。
- 后台生成完成后把同一草稿原子更新为 `pending`，并通过现有持久通知 Outbox 主动提示
  “草稿已生成，回复安装即可应用”；`not_needed` 和 `failed` 同样形成明确终态。
- 草稿仓储支持按 `session_id + status + created_at` 查询。安装参数为空或 Qwen 在重连后给出无效
  ID 时，宿主以当前 Session 最新 `pending` 草稿为准，不再让模型管理 opaque ID。
- 当当前 Session 存在 `pending/preparing` 草稿时，“安装、确认、继续、可以”等短确认由宿主确定性
  短路：直接安装，或立即说明仍在生成；不再额外调用 Qwen。
- 最近任务来源改为读取持久化 `interaction.finalized.task_id`，再读取对应 Task Trace；Engine 重启后
  不再依赖会被清空的 `ExecutionService.last_result`。
- Engine 启动时将上一次进程遗留的 `preparing` 草稿标记为 `failed`，避免永久卡在生成中；已经
  `pending` 的草稿保持可安装。
- Qwen Realtime 新增脱敏 Trace，后续可直接审计 Function Call 参数、工具结果和 Provider 事件，
  不再只能依靠外围 UI Event 反推。

### 验证

```text
.venv/bin/python -m pytest -q
190 passed in 7.06s

git diff --check
passed
```

对仍在磁盘上的真实知乎草稿执行 Engine IPC `submit_text(goal="继续")`：

```text
elapsed_seconds=0.078
status=accepted
message=Skill 'zhihu-article-discovery' 已安装并启用。
draft_status=installed
registry.skills.zhihu-article-discovery.enabled=true
```

该实测经过当前桌宠 Engine 与 Product Session，而不是直接调用 `SkillService.install()`。它证明
“Engine 重载后仅说继续即可恢复并安装”已经跑通；本轮没有重新付费调用真实 Qwen/Codex 生成第二份
草稿，因此“生成阶段前台立即回复 + 完成后真实语音通知”的 Provider 级时延仍需下一次自然使用时观察
新写入的 `runtime/qwen/events.jsonl`。本轮没有 commit 或 push。

## 2026-10-07：记忆关系图迁移到本地 Web 图引擎

### 决策与边界

保留 AppKit 的看板窗口、搜索、详情和删除交互，只把中间的关系图从手写
`NSBezierPath` 迁移到本地 `WKWebView + vis-network 9.1.9`。不启动 HTTP 服务，不访问
CDN，不改变 Engine 的 `memory_snapshot` 数据边界。第三方 JavaScript 和 MIT/
Apache-2.0 License 随仓库保存在 `assets/memory-graph/vendor/`。

### 实现

- 新图支持 ForceAtlas2 力导向布局、类型筛选、拖动节点、缩放/平移、Hover 全文、
  双击聚焦和视口适配。
- WebKit Message Handler 把点击的精确节点 ID 回传原生层，右侧详情和删除仍由
  BoxAgent Application/Memory API 处理。
- 同一节点对的平行边保留方向和颜色，但只允许一条边参与物理布局，避免
  多条关系把节点拉在一起。标签按关系类型聚合为“时间 ×2”等文本，完整 subtype
  保留在 Hover 和详情面板。

### 失败实验与修复

首次 WKWebView snapshot 显示工具栏和“3 个节点 · 10 条关系”，但 Canvas 为空。
JavaScript 诊断证明 DataSet、节点坐标、视口平移和 Canvas 尺寸均正常；问题是
vis-network 稳定化完成后关闭 physics 时，WKWebView 可能在最后一帧重绘后又排入
一次 Canvas clear。修复为原子替换 DataSet，稳定化完成后明确执行
`stopSimulation → fit → redraw`，并在 50/250 ms 后进行两次同世代重绘兜底。

### 验证

从正在运行的 Engine 通过 Unix Socket 读取真实 Jev-Mem snapshot，得到 3 个 `EVENT`
节点和 10 条 `SEMANTIC / CAUSAL / TEMPORAL` 关系。在独立 WKWebView 中执行同一
`setSnapshot` 代码，Canvas 成功绘制节点、方向箭头、聚合关系标签和中文节点摘要。
验收图保存在 `.runtime/pet/ui-check/memory-graph-web.png`。

```text
uv run --script scripts/pet.py --check
197 tests in 6.885s
OK

git diff --check
passed
```

`uv run --script scripts/pet.py --check-ui` 同时暴露了一个与记忆图无关的现有桌宠面板回归：
“长结果完整保留并支持滚动”断言失败；脚本把错误写入 JSON 但进程仍返回 0。
该失败不影响独立 WKWebView 记忆图验收，但桌宠 UI 回归脚本本身仍需单独修复。


## 2026-11-19：桌面角色待机性能优化首轮

本轮降低常驻伙伴的待机渲染与窗口更新开销。GPU 辅助进程的 CPU 占用短测概括约从 13% 到 9%，约减少 4 个百分点；主进程仍约占一个核心的 50%，耗电问题尚未解决。这是初步观察，不能据此推算 GPU 利用率、整机功耗或续航提升。

### 代码与配置变化

| 项目 | 修改前 | 修改后 | 数值含义 |
| --- | --- | --- | --- |
| 鼠标跟随检查 | 25 次/秒 | 10 次/秒，静止时不重复下发角色状态 | 配置频率降低 60%，不是 CPU 实测降幅 |
| 待机渲染 | 通常目标 30 帧/秒 | 目标 15 帧/秒；说话、动作时目标 30 帧/秒 | 目标值，未测实际平均帧率；拖拽原目标 60 帧/秒也改为 30 |
| Retina 像素比 | 上限 2 | 1 | 设备像素比至少为 2、同一 CSS 画布尺寸时，像素数为原来的 1/4；可能降低边缘清晰度 |
| 动画帧请求 | 持续 requestAnimationFrame，跳过部分渲染 | 定时后再请求下一帧 | 降低无效唤醒；未独立量化这项收益 |
| 待机动画积分 | 按约 60 Hz 拆分子步 | 待机约 30 Hz，动作约 60 Hz | 计算目标频率；非实测 CPU 指标 |
| 窗口后台行为 | 禁止后台节流 | 允许后台节流 | 隐藏窗口可节流；未独立量化 |
| 状态与显示器查询 | 音量变化也重复更新角色；走动等待期间反复查询显示器 | 角色相关状态变化才更新；等待走动时提前返回 | 减少重复 IPC 和原生查询；未独立量化 |

实现入口：[桌面宿主](../web/panel/desktop/host.cjs)、[VRM 渲染循环](../web/vrm/src.js)。游戏取帧和云端理解频率未在本轮调整。

### 测量条件与观察

2026-11-19（Asia/Shanghai），本机 macOS arm64、16 GB 内存、10 核 CPU；角色在副屏可见，语音关闭，《鸣潮》已退出，未观察到本任务的录制进程。使用 top 多次采样，忽略首次累计样本。CPU 百分比按单核计，100% 代表占满一个核心。

| 指标 | 修改前短测 | 修改后短测 | 结论 |
| --- | --- | --- | --- |
| GPU 辅助进程 CPU | 9.8%–14.0%，会话粗略概括约 13% | 8.4%–9.7%，粗略概括约 9% | 有下降观察；约 13→9 的相对变化约为 31%，仅是粗略值间的算术比较 |
| BoxAgent 主进程 CPU | 36.4%–51.3% | 46.5%–52.1% | 未显示改善，持续开销仍待定位 |
| 瓦数、电池耗电速率、续航 | 未测 | 未测 | 不能宣称省电 31% |
| 游戏帧率、卡死发生率 | 游戏未运行 | 游戏未运行 | 不能宣称已解决《鸣潮》卡顿或退出 |

前后采样间隔不同，其他应用负载也在变化，未做严格重复 A/B 测试；不能把变化归因于某一项修改。副屏角色显示已通过窗口截图检查，清晰度、动画流畅度和实际游戏并行体验仍需进一步验收。

### 验证与证据

- 桌面界面测试 133 项、VRM 动画测试 44 项，共 177 项通过；测试使用本机 Node 22.17.0。
- VRM 资源构建成功，git diff --check 通过。
- [测量转录](../experiments/performance/2026-11-19-avatar-idle/measurements.json)保留采样时间和进程指标。转录来自本次会话工具输出，不冒充原始 top 日志；约 13→9 也不是对转录行计算出的平均值。
- [界面测试日志](../experiments/performance/2026-11-19-avatar-idle/panel-tests.log)、[动画测试日志](../experiments/performance/2026-11-19-avatar-idle/vrm-tests.log)已保留。

后续每次可量化优化继续追加日期、条件、前后指标、采样方法、证据与局限；工程要求已写入 [AGENTS.md](../AGENTS.md)。下一轮重点是仍持续约 50% 的主进程 CPU，以及游戏并行时的实际功耗和延迟。

## 功能与修复简记

### 2026-11-21 · 展示形态与显示屏独立配置

- **背景**　桌宠和无触屏硬件各自支持日常与陪玩，外接屏幕也可以当普通桌面使用。
- **问题**　旧版指定副屏会自动铺满角色背景，导致普通外接屏与专用硬件共用一套窗口行为。
- **决策与做法**　将展示形态和屏幕位置独立保存。桌宠保持透明，360 点小窗跟随角色。硬件偏好在指定副屏上启用雾紫舞台，聊天展开时预留侧边，收起后还给角色。旧副屏配置迁移为硬件偏好，屏幕断开时安全回到透明桌宠。 [显示设置与迁移](desktop-displays.md)
- **效果**　137 项桌面测试、构建和单屏 Electron 实机冒烟通过。模拟双屏覆盖旧配置迁移与热插拔。连接 1920 × 720 扩展副屏后，实机确认同一副屏可分别显示透明桌宠和雾紫舞台，展开与收起聊天、独立拖动、任务定位、缩放和切回主屏通过。硬件舞台实测空闲走动，打开聊天后停止走动。360 点桌宠小窗保留灵动岛、输入和单排工具栏。物理拔插仍待验证。 [窗口回归](../web/panel/tests/desktop-displays.test.cjs) · [双屏实机用例](../web/panel/tests/desktop-display-smoke.cjs) · [走动实机用例](../web/panel/tests/desktop-walk-smoke.cjs)

### 2026-11-21 · 统一语音播报调度

- **背景**　LoL 原先在事件命中后直发实时语音，微信来信走 Inbox、Outbox 和语音队列。
- **问题**　用户说话、击杀短评和微信同时到达时，需要统一决定先说哪句。LoL 的空闲播报延迟也需要保持在原有量级。
- **决策与做法**　复用实时语音的单个投递循环。用户交流优先。LoL 排队最多保留最新一条，从检测起 3 秒内允许起播，起播才开始冷却。已经等过一轮的微信优先，微信在起播时确认送达并刷新聊天历史。用户在起播前打断时，等回答后再播，已经起播的微信只播一次。 [语音调度实现](../src/boxagent/infrastructure/runtimes/qwen/realtime.py) · [LoL 有效期](../src/boxagent/application/lol_companion.py)
- **效果**　离线回归覆盖抢占、过期、连续 LoL 候选和微信起播前后打断。实际 AOQ 与 WebSocket 用合成来信测试，同时入列时设备回执均为先 LoL、后微信。全量 675 项通过，13 项跳过，Pyright 无错误。 [时序回归](../tests/test_speech_scheduling.py) · [实机探针](../scripts/experiments/voice_scheduling_probe.py) · [测量数据](../experiments/performance/2026-11-21-speech-scheduling/measurements.json)

本机 macOS 使用默认输出设备、关闭麦克风，播放同一句合成 LoL 短评。真实语音计时从短评交给语音入口开始，到本地输出设备起播回调为止。对比采用同一条 AOQ 连接交替直发和经调度发，每组剔除 1 次预热。额外的本地模拟用无网络的握手和模型桩，只计时到 `response.create` 调用。

| 方法 | 样本 | 直发 | 经调度发 |
| --- | --- | --- | --- |
| 本地路由 | 每组 1000 次 | p50 0.001 ms / p95 0.003 ms | p50 0.016 ms / p95 0.033 ms |
| AOQ 设备起播 | 每组 8 次 | p50 906 ms / 最大 1015 ms | p50 937 ms / 最大 1070 ms |
| WebSocket 分时设备起播 | 改动前后各 8 次 | 改动前 p50 903 ms / 最大 1087 ms | 改动后 p50 1083 ms / 最大 1628 ms |

本地路由开销可单独比较，真实语音包含网络和模型波动，尤其是分时跑的 WebSocket 两组。设备回调没有经过声学录制。真实 LoL 对局的采样延迟、开麦实玩和真实微信来信联测仍待验收。 [原始输出解析与样本](../experiments/performance/2026-11-21-speech-scheduling/measurements.json)

### 2026-11-21 · 微信群聊免打扰

- **背景**　陪玩时，书书会主动播报微信来信。
- **问题**　微信里已开启免打扰的群，仍可能触发 BoxAgent 的气泡和语音通知。
- **决策与做法**　在微信事件进入通知决策前读取 `contact.chat_room_notify`。已免打扰的群记为已处理，跳过主动通知。原文仍可通过微信历史查询。 [读取实现](../src/boxagent/infrastructure/wechat/database/reader.py) · [通知接入](../src/boxagent/bootstrap/external_events.py)
- **效果**　本机只读检查成功读取 52 个群聊的通知字段。回归覆盖免打扰群保持静默、普通群和私聊正常生成通知，以及静默后仍能查到历史。全量 669 项测试通过，另有 13 项跳过，Pyright 无错误。字段取值沿用已在 Windows 微信 4.1.13.12 验证的映射，macOS 客户端的开关对照待验证。 [事件回归](../tests/test_external_events.py) · [读取回归](../tests/wechat/test_reader.py) · [字段映射依据](https://github.com/qixinmin1994/WeChatNotifier/blob/main/wechat_notify.py#L258-L266)

### LoL 多杀和对局结束播报纠错 · 2026-11-21 补记

- **背景**　书书根据 LoL 本地对局事件主动点评。
- **问题**　实玩时出现过把 `3/0/0` 说成三杀，以及拆掉中路高地就宣布对局结束。
- **决策与做法**　多杀播报取本人 `Multikill` 事件的连杀数。`InhibKilled` 只播报高地水晶被摧毁，`GameEnd` 才触发对局结束。 [事件策略](../src/boxagent/domain/proactivity/lol.py)
- **效果**　累计 KDA、真实连杀、高地与对局结束的回归用例通过。更新后的实际对局播报待复测。 [LoL 回归](../tests/test_lol_companion.py)

### 2026-11-20 · 显式开启陪玩并同步 LoL

- **背景**　陪玩时玩家可能长时间专注操作，日常语音则需要有明确的结束方式。
- **问题**　玩家需要知道陪玩是否已开启。日常语音的空闲计时也会影响陪玩时的语音连接。
- **决策与做法**　提供显式陪玩入口。开启后在对话轮次注入陪玩语境，并豁免日常语音空闲计时。同步 LoL 本地对局事件和主动短评。 [使用入口](setup.md) · [LoL 陪玩设计](需求/GAME-LOL-01-LOL主动陪玩.md)
- **效果**　陪玩入口和 LoL 集成分别落在 `ea6d961`、`5d997a0`。自动化覆盖陪玩模式切换、LoL 轮询与忙时跳过播报。 [陪玩回归](../tests/test_lol_companion.py)

### 2026-11-21 · 角色渲染随显示器像素密度切换

- **背景与问题**　11 月 19 日待机优化将角色画布固定为 1×，在 Retina 主屏上由系统放大，损失头发和服装边缘细节。
- **决策与做法**　VRM 画布按所在显示器的像素密度渲染，上限 2×。通过尺寸与像素密度变化事件更新绘图缓冲，跨屏时自动切换。待机与动作的渲染目标维持 15 和 30 FPS。 [VRM 渲染](../web/vrm/src.js)
- **效果**　在同一台 Mac、同一 252 × 182 点角色画布上，读取真实 Electron 加载的 VRM 画布尺寸。主屏 2× 的缓冲从 252 × 182 像素变为 504 × 364 像素，像素数 45,864 → 183,456。原生 1× 的副屏在桌宠和硬件形态下均为 252 × 182 像素。切回主屏后恢复 2×。137 项桌面和 44 项 VRM 测试通过，两套前端构建和双屏实机冒烟通过。实测指标是缓冲像素数，较密的主屏画布增加每帧渲染负载，功耗、掉帧与游戏并行尚未量化。 [实测数据](../experiments/performance/2026-11-21-avatar-sharpness/measurements.json) · [双屏实机用例](../web/panel/tests/desktop-display-smoke.cjs)

### 2026-11-21 · 收窄副屏聊天并提供舞台背景切换

- **背景与问题**　1920 × 720 超宽副屏上的聊天原按半屏分配，实际宽 952 点。人物沿用桌宠的尺寸，舞台背景固定为雾紫。
- **决策与做法**　横屏聊天宽度限制在 480 点内，保留任务灵动岛和输入区。硬件舞台的 100% 按可用高度与人物实际边界自适应。伙伴控制台提供雾紫和原版粉红两种预设，选择在本机持久化，即时更新舞台。 [布局](../web/panel/desktop/displays.cjs) · [设置入口](../web/panel/src/pages/ControlsPage.tsx)
- **效果**　连接 12.3FHD 的真实 Electron 测试中，聊天宽 480 点。同屏、同一 100% 设置下，桌宠的角色命中区域高 172 点，切换硬件舞台后高 447 点，含动作预留空间。双屏实测覆盖切换两种背景、人物持续渲染、展开收起和跨屏；放大后的角色正常走动，展开聊天时暂停。138 项桌面测试及构建通过。缩放达到屏幕边界后保持全身可见。未测尺寸增大后的渲染功耗。 [双屏实机用例](../web/panel/tests/desktop-display-smoke.cjs) · [偏好和窗口回归](../web/panel/tests/desktop-displays.test.cjs)
- **后续调整**　用户反馈人物仍小。将硬件舞台的 100% 目标从约六成可用屏高提高到八成，保留用户已保存的百分比和手动调节。仍在同一块副屏用 100% 验证，角色窗口高度从 447 到 576 点。逐行数经典粉红截图中角色深色像素的跨度，约从 320 到 410 像素，表情和姿态会影响这一近似值。138 项桌面测试、滑杆和重置的 Electron 测试、双屏和走动实测均通过。角色绘图缓冲从 654 × 472 到 844 × 609 像素，功耗未测。 [尺寸逻辑](../web/panel/desktop/displays.cjs) · [滑杆实测](../web/panel/tests/pet-scale-smoke.cjs)

### 2026-11-21 · 桌宠聊天定位到肩部

- **背景与问题**　桌宠小窗按包含发丝、投影和动作余量的命中框定位，并与人物底边对齐。放大到 341% 时，小窗容易落在旁边偏下的位置，外圈桌面也被共享页面底色遮住。
- **决策与做法**　利用模型首帧的肩部位置停靠聊天，给袖口留出空间。标题栏的小尖角指向角色，小窗跟随人物拖动，空间有限时换侧或上下停靠。聊天窗口在角色命中层之上，输入框和任务灵动岛继续可用。共享页面底色在小窗内改为透明外沿。 [窗口定位](../web/panel/desktop/layout.cjs) · [角色锚点](../web/vrm/src.js)
- **效果**　139 项桌面测试和 44 项 VRM 测试通过。实机模拟数据以 341% 加载真实模型，确认小窗按肩部定位、标题栏高差约 1 点以及外沿像素全透明。完整桌宠和双屏冒烟通过，覆盖分组拖动、任务面板、输入、焦点及硬件舞台切换。动态动作幅度与换装会影响局部留白，真实会话仍可在重开后核对。 [实机用例](../web/panel/tests/desktop-smoke.cjs) · [停靠回归](../web/panel/tests/desktop-displays.test.cjs)

### 2026-11-21 · 桌宠透明区域鼠标穿透

- **背景与问题**　桌宠通过独立窗口绘制和接收鼠标。命中窗口层级高于画面，并覆盖包含透明空白的矩形，导致伙伴控制台的背景选择可能触发打开小窗。
- **决策与做法**　桌宠画面和命中窗口共用层级，macOS 前台控制台排在两者上方。桌宠沿用首帧裁剪的像素数据生成命中图，透明区和投影透传。拖拽期间保留鼠标捕获，日常动画沿用首帧轮廓。 [窗口逻辑](../web/panel/desktop/host.cjs) · [控制台层级](../web/panel/main.cjs)
- **效果**　实机 Electron 读取到控制台层级为 6，桌宠绘制和点击窗口同为 3，控制台失焦后恢复普通层级。以同一个真实模型的透明区和实体区坐标驱动原生鼠标开关，验证穿透和正常交互。140 项桌面测试、45 项 VRM 测试、构建及完整桌宠冒烟通过。人物动作边缘沿用首帧采样，操作系统真实鼠标点击仍可重启后人工核对。 [实机与回归](../web/panel/tests/desktop-smoke.cjs)

### 2026-11-21 · 本机脚本版唤醒开关核验

- **背景与问题**　脚本版启动后四项权限均已授权，引擎也是就绪状态，但未启动唤醒监听。本机没有保存常驻唤醒偏好，启动时沿用了默认关闭。
- **决策与做法**　在当前机器开启常驻唤醒，保持应用的默认策略及原有系统授权。补记原生监听进程启动、异常退出和命中事件，便于区分未启动、未识别及后续语音问题。 [诊断事件](../web/panel/desktop/wake-word.cjs)
- **效果**　使用固定脚本宿主再次启动，确认麦克风、语音识别、屏幕录制、辅助功能均为已授权，监听进程随桌宠启动并持续运行超过一分钟。140 项桌面测试通过。真人口令识别及起播待实测。 [回归](../web/panel/tests/wake-word.test.cjs)

### 2026-11-21 · 在 macOS 全屏应用内打开桌宠聊天

- **背景与问题**　角色出现在全屏应用上，但点击后普通 Electron 聊天窗口可能留在桌面空间。旧版实测在另一个进程的全屏窗口上打开聊天时，Electron 报告窗口已显示，macOS 的当前可见窗口列表仍没有小窗。
- **决策与做法**　macOS 的悬浮角色、聊天和任务窗口使用可跨全屏空间的原生面板。显示窗口时维持当前应用的激活状态，文字输入取得面板焦点。窗口注册到所有空间时跳过应用身份转换。 [窗口创建](../web/panel/desktop/host.cjs)
- **效果**　在另一个真实 AppKit 全屏进程上，通过角色点击的应用入口打开聊天并输入文字。macOS 前台仍是该全屏应用，角色和小窗同时留在屏幕上。140 项桌面测试及完整桌宠、真实双屏切换和控制台层级实测通过。Codex 自身全屏和物理鼠标操作可在日常使用时复核。 [全屏实机用例](../web/panel/tests/desktop-fullscreen-smoke.cjs)

### 2026-11-21 · 显示器事件读取已销毁的角色窗口

- **背景与问题**　角色渲染和鼠标命中由两个窗口承载。显示器更新事件在角色原生窗口已销毁、宿主仍持有引用时访问 `getBounds()`，触发 Electron 主进程的 `Object has been destroyed` 弹窗。
- **决策与做法**　任一层关闭时摘除角色引用并释放配对窗口，显示器刷新先检查两层是否有效。换装过程中窗口关闭时保留原角色，过期提交和关闭回调不会恢复已清理的状态。 [窗口生命周期](../web/panel/desktop/host.cjs)
- **效果**　复现了与截图一致的异常栈，修复后 141 项桌面测试通过。真实 Electron 双屏冒烟主动销毁渲染窗口并投递显示器变更事件，验证命中层一并移除、聊天窗口仍能查询状态。 [事件顺序回归](../web/panel/tests/desktop-displays.test.cjs) · [双屏实机用例](../web/panel/tests/desktop-display-smoke.cjs)

### 2026-11-21 · 桌宠聊天小窗放宽标题栏

- **背景与问题**　360 点桌宠小窗中，角色状态、任务灵动岛和右侧工具挨得太近。
- **决策与做法**　桌宠小窗外框宽高同比例增大 15%，默认宽 414 点，高度上限 345 点。400 点以上的窗口中，标题三组间距从 6 点增到 10 点，并为角色状态留出更多宽度。窄屏仍按可用区域适配。 [尺寸](../web/panel/desktop/layout.cjs) · [标题栏](../web/panel/src/companion/companion.css)
- **效果**　141 项桌面测试及构建通过。真实桌宠检查了长历史、文字输入、标题栏间距，真实双屏回归确认无触屏硬件的小窗按 480 点宽显示。 [桌宠实机用例](../web/panel/tests/desktop-smoke.cjs) · [双屏实机用例](../web/panel/tests/desktop-display-smoke.cjs)

### 2026-11-21 · 角色气泡、聊天收起与陪玩贴边控制

- **背景与问题**　短回复和主动来信会反复展开聊天，游戏全屏时完整桌宠也可能遮挡操作。桌宠和无触屏副屏需要独立的阅读时长。
- **决策与做法**　短回复和微信来信优先用角色旁的气泡，任务进度在收窗后回到角色脚下。聊天在桌宠等待 20 秒、副屏硬件等待 12 秒，较长回复延长阅读时间，讲话、输入、草稿、查看历史和待确认均暂停。支持语音展开、收起与暂时保留。陪玩开启且对应游戏处于前台时，在游戏所在屏幕显示书书的半头像，点击头像切换一排控制。关麦保留只播放的语音连接，静音只影响陪玩短评，结束陪玩保留仍打开的麦克风会话。 [展示逻辑](../web/panel/desktop/host.cjs) · [陪玩音频](../src/boxagent/application/assistant.py)
- **效果**　144 项桌面、45 项 VRM、676 项 Python 测试通过。Pyright 无错误，有一条既有 PyAudio 导入警告。桌面测试使用可控时钟验证两种收窗时限、输入和确认保护。真实 Electron 单屏、双屏和陪玩展示冒烟通过，陪玩展示用模拟事件验证头像、单条微信正文、关麦和静音时保持展开及结束后恢复角色。本机脚本已重启，Engine 和唤醒监听已运行。LoL 和《鸣潮》实际全屏、真人口令与真实微信来信仍待实测。 [桌面回归](../web/panel/tests/desktop-displays.test.cjs) · [Electron 冒烟](../web/panel/tests/desktop-smoke.cjs)

### 2026-11-21 · 气泡贴近脸侧，任务状态贴近鞋底

- **背景与问题**　短气泡按宽度上限和肩部留白定位，短句在角色左侧会多出一段空隙。状态条沿用含阴影及动作余量的窗口底边，放大后与鞋底相距明显，也缺少任务状态点。
- **决策与做法**　首帧确定脸侧和鞋底，之后用骨骼投影跟踪姿态及缩放。气泡按实宽从对应侧贴住，沿用可读字号。小窗收起时，脚下胶囊显示日常、陪玩或任务状态，做任务时显示蓝点和当前步骤。骨骼位置在渲染层内传递，日常动画无需额外读取像素。 [渲染位置](../web/vrm/src.js) · [气泡与状态条](../web/panel/src/companion/stage.tsx)
- **效果**　真实 Electron 使用书书模型在 100% 和 341% 下复测。短句气泡两次都是 80 点宽、14 点字号，距脸侧锚点约 9 点。按渲染图鞋底像素核对，任务状态条分别距鞋底约 7 和 8 点，展开小窗后回到顶部任务灵动岛。144 项桌面、45 项 VRM 测试、构建及双屏冒烟通过。测量取待机姿态，幅度较大的动作会改变局部间距。 [实机用例](../web/panel/tests/desktop-smoke.cjs)

### 2026-11-21 · 用语音开启 LoL 陪玩

- **背景与问题**　小窗可开启 LoL 陪玩，语音工具的原有开关只控制《鸣潮》陪玩。
- **决策与做法**　在现有语音工具里添加可选游戏参数。选择 LoL 或《鸣潮》时复用小窗按钮的陪玩会话入口，语音连接已打开时直接复用。用户只说「退出陪玩」时关闭当前模式。 [语音工具](../src/boxagent/infrastructure/runtimes/qwen/realtime.py) · [模式切换](../src/boxagent/application/assistant.py)
- **效果**　覆盖语音工具开启 LoL、拒绝未知游戏、复用麦克风及退出。676 项 Python 测试通过，Pyright 无错误且保留一条既有 PyAudio 导入警告。本机脚本已重启，Engine 和唤醒监听就绪。真人口令到模式启动仍待实测。 [入口回归](../tests/test_lol_companion.py)

### 2026-11-21 · 修复 LoL 独占全屏头像与明确语音口令

- **背景与问题**　实机已收到 LoL 对局数据，游戏窗口在 macOS 独占全屏屏蔽层，普通窗口筛选将其跳过。第一次语音转写丢了游戏名，后一次识别出「撸啊撸」后，切换仍要通过模型工具调用。
- **决策与做法**　仅在 LoL 对局进程处于前台且有可见游戏窗口时识别其独占全屏层。28 × 48 点头像使用游戏层上方一级，离开游戏时隐藏并恢复层级。包含游戏名的明确陪玩口令由宿主直接执行，再让语音模型确认结果。小窗按实际模式状态点亮。 [窗口识别](../src/boxagent/infrastructure/perception/qwen_mlx.py) · [头像层级](../web/panel/desktop/host.cjs) · [语音入口](../src/boxagent/domain/interaction/service.py)
- **效果**　本机脚本重启后恢复 LoL 陪玩，读取真实对局屏幕的窗口列表，头像层级为 2147483629，游戏为 2147483628，游戏保持前台。145 项桌面和 678 项 Python 测试通过，Pyright 无错误，保留一条既有 PyAudio 警告。实体鼠标操作、真人再次发出完整口令和其他机器的独占全屏仍待实测。 [窗口回归](../web/panel/tests/desktop-displays.test.cjs) · [语音回归](../tests/test_game_mode.py)

### 2026-11-21 · 陪玩静音同时截断正在播的游戏短评

- **背景与问题**　用户点静音后，LoL 短评继续播完尾巴。一次现场日志中，静音状态更新到这句播放结束间隔约 0.68 秒。后续普通对话仍按原设定播放。
- **决策与做法**　语音运行时保留正在输出的游戏回应身份，静音时立即清空该游戏音频并取消仍在生成的回应，撤销已排队的短评。已生成完但仍在播放的 AOQ 音频也调用本地中断。对话和微信走原播报链路，悬浮球提示说明静音范围。 [语音中断](../src/boxagent/infrastructure/runtimes/qwen/realtime.py) · [悬浮球提示](../web/panel/src/companion/game-dock.tsx)
- **效果**　Electron 模拟陪玩测试通过关麦与静音，运行时测试覆盖正在生成、已生成完的 AOQ 播放、排队短评和微信、普通对话互不影响。145 项桌面、681 项 Python 测试和前端构建通过，Pyright 无错误，保留一条既有 PyAudio 警告。脚本版已重启，真实对局中修复后的停声时点待复测。 [播放回归](../tests/test_lol_companion.py) · [AOQ 回归](../tests/test_aoq.py)

### 2026-11-21 · 陪玩版 macOS 安装验收

- **背景与问题**　验证陪玩版从源码构建到 DMG 安装的流程。首次验收发现 `/var` 与 `/private/var` 的路径差异会被误判为移动 App，导致已安装的本地组件无法复用，重启时 Engine 无法启动。
- **决策与做法**　比较随包 Python 的实际路径，App 移到不同来源时仍要求修复组件。复用依赖时重建 VRM 和面板，测试包可分别存放，SHA-256 清单可以随 DMG 复制后直接校验。冒烟脚本设定请求超时，提供隔离的测试钥匙串选项。 [打包入口](../scripts/build-dist-mac.sh) · [路径回归](../web/panel/tests/packaged-runtime.test.cjs) · [成品冒烟](../scripts/smoke-packaged-app.mjs)
- **效果**　Apple Silicon 0.1.2 测试 DMG 通过摘要和镜像校验。推出镜像后，复制安装的 App 通过严格签名检查、首次启动、离线安装 core/Jev/vision、本地模型加载、Engine 重启及微信客户端准备。微信准备阶段使用 Chromium 测试钥匙串，系统钥匙串授权、账号登录和跨机器验收仍待实测。146 项桌面、45 项 VRM、681 项 Python 测试通过，Python 另有 13 项跳过，Pyright 无错误且保留一条既有 PyAudio 警告。 [发包指南](macos-distribution.md)

### 2026-11-22 · 建立 Python 自动质量门禁

- **背景与问题**　仓库已有 Python 3.12、uv 和 pytest。项目以未安装的根目录包运行，CI 缺少 Ruff 与 strict mypy 检查。
- **决策与做法**　使用 uv 生成的应用包配置，把源码迁到 `src/boxagent`，注册桌宠命令和 `py.typed`。更新桌面子进程、源码热重载和 macOS 打包的导入路径。Ruff 启用 `E/F/I/UP/B/SIM`，mypy 对第一方源码启用 strict。初版 `f136566` 使用既有诊断基线。 [工具配置](../pyproject.toml) · [CLI 冒烟](../tests/test_cli.py)
- **效果**　Ruff 还有 1,429 项既有诊断，mypy 还有 1,632 项，新增为零。临时注入的 Ruff 未使用导入与 mypy 返回类型错误均被拦截。Pyright 使用 uv 解释器时通过。pytest 通过 682 项、跳过 13 项，前端构建及 146 项 Electron 测试通过。wheel 与打包暂存目录的入口和类型标记已核对。签名 DMG 的安装和桌宠实机启动仍待验收。

### 2026-11-23 · CI 直接运行 Ruff、mypy 和 pytest

- **背景与问题**　团队要求使用 uv 和三个工具的原生命令，CI 需要给出完整诊断并展示各项检查结果。
- **决策与做法**　移除自写检查脚本和诊断基线。CI 分步运行 `uv run --locked ruff check`、`uv run --locked mypy` 和 `uv run --locked pytest`，保留 Pyright。清理 Ruff 报出的导入、行宽和测试问题，补齐会话持久化、日志、上下文记录、Engine IPC 等路径的类型。 [CI](../.github/workflows/verify.yml) · [会话存储](../src/boxagent/infrastructure/persistence/jsonl_session_repository.py) · [Engine IPC](../src/boxagent/interfaces/engine/client.py)
- **效果**　本地 Ruff 从 1,429 项降到零，strict mypy 从 1,632 项降到 900 项。pytest 682 项通过、13 项跳过，Pyright 使用 uv 解释器时无错误或警告。mypy 仍会使 CI 失败，剩余诊断以语音运行时、应用编排和执行层为主。远程 CI 和桌宠实机行为待验证。

### 2026-11-23 · strict mypy 清零

- **背景与问题**　直接启用 strict mypy 后，CI 覆盖范围内还有 900 项诊断，主要来自语音和任务运行时、应用装配、记忆和原生接口。
- **决策与做法**　补齐运行时工厂、异步回调和内部记录的类型，在 JSON 和原生 SDK 入口校验动态数据。将 PyAudio 类型存根锁定为开发依赖，为项目使用的 PyObjC 接口添加存根。沿用 Python 3.12、strict、既有检查范围及 CI 中的三条原生命令。 [检查配置](../pyproject.toml) · [任务执行器](../src/boxagent/agent/harness/executor.py) · [语音运行时](../src/boxagent/infrastructure/runtimes/qwen/realtime.py)
- **效果**　macOS 上 `uv run --locked mypy` 检查 224 个文件，零诊断。Ruff 通过，两条全量 pytest 命令均通过 682 项、跳过 13 项。Pyright 使用 uv 解释器时无错误或警告，直接执行时有一条 PyAudio 源码发现警告。Jev-Mem 专用环境补跑通过 12 项，Windows 原生 TCP 用例待实机。Electron 146 项和 VRM 45 项通过，两个前端均构建成功。
- **实机复测**　真实 Engine 通过 AOQ 处理测试文本，拿到设备起播和回复入库证据。AOQ 调度探针的设备回执顺序为 LoL 短评、合成微信提醒。AOQ 合成录音上行通过听写和回复文本检查，该回合未取得起播回执，真人麦克风往返待测。真实 WebSocket 备用链路、Codex App Server 接 DeepSeek 结构化回合和本机离线 MLX 推理通过。本地 App 通过临时签名检查，DMG 通过摘要和镜像校验。成品在隔离目录通过 Onboarding、core/Jev/MLX 初始化、Engine 和固定版本微信客户端准备。 [音频探针](../scripts/experiments/voice_scheduling_probe.py) · [打包冒烟](../scripts/smoke-packaged-app.mjs)
- **桌面复测与剩余项**　真实双屏、桌宠渲染、主题和缩放通过，合成相机帧通过渲染器和 Python 链路。相机按钮布局断言和原生全屏空间断言在当前分支和质量基线前的 `1800c8b` 均能复现。相机冒烟启动原始 Electron 会显示本地运行权限说明，该测试宿主缺少语音唤醒助手和辅助功能授权。安装预检报告本机选中的 Codex 可执行文件未签名。远程 CI、真实微信账号和 Windows 待验证。 [相机冒烟](../web/panel/tests/camera-smoke.cjs) · [全屏冒烟](../web/panel/tests/desktop-fullscreen-smoke.cjs) · [本地权限面板](../web/panel/desktop/local-permissions.cjs)

### 2026-11-23 · 独立 Engine 默认使用 DeepSeek

- **背景与问题**　独立启动 Engine 时，命令行默认值固定为 `codex`，桌宠的共享配置在未配置时使用 `deepseek`。
- **决策与做法**　独立 Engine 仅在收到显式 `--task-provider` 时覆盖共享配置。省略参数时读取 `BOXAGENT_TASK_PROVIDER`，未配置时使用 DeepSeek。 [Engine 入口](../src/boxagent/entrypoints/engine.py) · [共享配置](../src/boxagent/bootstrap/settings.py)
- **效果**　CLI 回归覆盖两种配置值和显式参数的双向覆盖。独立 Engine 使用默认配置和显式 `codex` 均通过启停与 IPC 冒烟。Ruff、strict mypy 和使用 uv 解释器的 Pyright 通过，pytest 通过 683 项、跳过 13 项。真实模型回合见上一轮实机复测。 [CLI 回归](../tests/test_engine.py)

### 2026-11-23 · LoL 知识工具扩展与真实模型检索验证

- **背景与问题**　已有 Data Dragon 工具只覆盖正式名称的英雄和装备。中文外号、符文、召唤师技能和基础教学缺入口。同一名称在竞技场等模式出现多条记录时，原实现直接返回查无资料。
- **实现**　复用前台 lookup_lol_knowledge，增加常用英雄外号、符文、召唤师技能、六类带来源的本地教学条目，以及按补丁查询的 CommunityDragon 英雄补充。同名装备和召唤师技能优先选择召唤师峡谷并返回模式提示，准确 ID 保持原有查询语义。版本目录写入缓存，离线回退时返回实际缓存版本。基础条目为本地整理，动态数值仍查版本化数据。Wiki 复用已有 search_web/read_webpage，并要求读取正文后再作引用。
- **验证**　全量 Python 测试 684 passed、13 skipped、124 subtests passed；Pyright 零错误，保留既有 PyAudio source-resolution 警告。通过应用前台工具真实查询 16.23.1 的石头人、瞎子、女枪、无尽之刃、不灭之握、闪现和补刀知识，以及 CommunityDragon 16.23 的墨菲特资料，八组均成功。CommunityDragon 首次 urllib 请求超时，另用 HTTPS curl 完整下载同一补丁公开 JSON 后校验英雄 ID 并写入本地缓存。将两个下载函数改为抛出网络错误后，八组缓存查询仍成功。真实千问 WebSocket 测试使用正常的模型工厂和工具回传，无麦克风、无扬声器，模型主动查询后回答“石头人的Q是地震碎片，能造成伤害并偷取移速。”。本地桌宠重启后 Engine health 为 ready。
- **限制**　当前 DeepSeek Fetch 对 Wiki 请求返回 authentication_failed，尚未完成 Wiki 正文在线接入验证，也没有离线安装整站百科。CommunityDragon 首次在线下载仍取决于网络。基础教学不包含完整的伤害公式、兵线教程或版本出装排行榜。真实喊话、声学播放和游戏内问答待人工复测。模型探针因本机 SOCKS 依赖缺失，改用测试连接的 direct 参数完成，不更改生产代理配置。新版 LaunchServices 启动在本机停在文件打开阶段，本轮使用终端直接启动现有产品 bundle，Engine 已就绪；没有改变仓库启动代码。
- **入口**　[静态资料与缓存](../src/boxagent/infrastructure/games/data_dragon.py)、[本地教学](../src/boxagent/domain/proactivity/lol_basics.py)、[工具路由](../src/boxagent/application/assistant.py)、[回归](../tests/test_lol_knowledge.py)、[Riot 新手指南](https://www.leagueoflegends.com/en-us/how-to-play/)、[CommunityDragon](https://communitydragon.org/docs)。

### 2026-11-23 · 百炼联网来源与 LoL Wiki 正文读取

- **背景与问题**　当前 DeepSeek 官方 Key 的普通对话和账户接口均返回 401；现有百炼 Key 能调用百炼托管的 DeepSeek，但百炼不存在同路径的 /v1/tools/fetch。直接替换 Key 不能修复网页读取。
- **实现**　增加可选 BOXAGENT_WEB_PROVIDER=bailian，复用现有 DASHSCOPE_API_KEY、Workspace 与地域，通过 DashScope 原生 qwen-plus 联网搜索的 search_info.search_results 返回真实来源。只使用搜索元数据，不将模型生成的文字或网址当作网页证据。LoL Wiki 词条通过该站公开 MediaWiki parse API 读取，去除 HTML 标签与脚本样式，由现有 read_webpage 工具返回正文、来源、截断和外部数据标记。固定 HTTPS Wiki 域名、不跟随重定向、正文大小限制，Wiki 请求不携带模型 Key。其他网站继续交给原有 Fetch 适配器。默认服务保持 deepseek，本机 .env.local 显式选择 bailian。
- **测试与结果**　全量 Python 测试 688 passed、13 skipped、128 subtests passed；Pyright 零错误，既有 PyAudio 警告一条。百炼原生检索接口实测返回搜索来源。正常应用工具 read_webpage 读取 Armor 词条成功，返回 12000 字符及截断标记。真实千问模型主动调用 read_webpage 成功，依据词条回答“护甲只减免物理伤害。”。无麦克风与扬声器的测试连接使用 direct 代理选项，不改生产代理。回归覆盖搜索元数据缺失时不能伪造来源、拒绝非 Wiki／凭据／内网链接、Wiki 请求不携带 Authorization，以及其他网站保留原有读取路径。
- **限制**　百炼搜索本次短测的结果相关性不稳定；搜索返回来源不等于已读到相关正文。Wiki 英文正文由前台模型解释成中文。其他网站正文读取仍需要原有服务的有效 Key，当前 DeepSeek Key 仍返回 401。真实麦克风、游戏内对话以及整站离线镜像未验证。
- **入口**　[百炼适配器](../src/boxagent/infrastructure/web/bailian.py)、[Wiki 读取](../src/boxagent/infrastructure/web/lol_wiki.py)、[装配](../src/boxagent/bootstrap/web.py)、[回归](../tests/test_bailian_web.py)。

### 2026-11-23 · 首批赛事文化库、按需查阅与主动接梗偏好

- **背景与问题**　技能和装备资料不覆盖比赛梗与职业名场面。需要保存可核对的事实和出处，并把解释、偶尔接梗以及个人偏好分开处理，避免每轮重复、口头承诺保存却未实际写入，或随意补写比赛细节。
- **实现**　新增 assets/knowledge/lol-culture.json，首批 10 条覆盖天神下凡、双劫大战、xPeke 偷家、inSec 回旋踢、Bin 剑姬五杀、Deft 拆家遇高地复活、DRX 征程、Faker 发条高光及 Faker/Uzi 名人堂。条目包含别称、选手、英雄、事件、事实摘要、使用语境、避免误用、出处类型与复核日期。视频时间点未核对时留空。通过正常前台工具 lookup_lol_culture 检索，解释模式返回最多三条及来源卡片，未知内容复用已有 search_web 临时核对。主动接梗模式默认至少间隔 10 分钟，跳过最近五个条目和用户屏蔽项；检索时预留，重试或并发不会重复消耗同条候选。set_lol_culture_preference 保存全部开关和指定梗偏好到本机数据目录，明确询问出处仍可查询。
- **模型联调**　首次真实千问测试查梗成功，但关闭偏好时只口头答应；增强工具与系统约定后，模型实际调用保存工具，并在主动接梗已关闭时继续查到 Bin 的决赛五杀资料。另一次回答曾自行补写资料没有记录的残血与人数；为文化工具结果增加单独的回复约束，复测只解释条目已有事实。最后实测输出为“TheShy 在 2018 年 S8 半决赛用剑魔打出的名场面，IG 对 G2 那场”。探针用临时偏好文件、无麦克风／扬声器的真实 WebSocket 模型连接，未修改用户偏好。
- **验证**　自动化覆盖别称检索、赛事及出处、并发预留、冷却与最近条目、重启后持久化、全部关闭与单项屏蔽／恢复、关闭后仍可明确查询、未知内容按需检索且不修改经典库。全量 Python 测试 692 passed、13 skipped、133 subtests passed；Pyright 零错误，保留既有 PyAudio source-resolution 警告。重启后 Engine health 为 ready。真实麦克风、声学播放及游戏内接梗仍待人工复测。
- **边界**　这是经典库与按需查阅的第一阶段，当前收录 10 条，未扩充到先前讨论的 30–50 条。视频出处按可访问的官方标题、描述和文章核对，不声称已完整观看全部视频。实时游戏事件自动点评沿用既有链路，本轮新增能力在前台模型的检索和聊天工具中使用。保留模型回答的不确定性，不能只凭历史典故声称观察到用户复刻操作。外部检索的相关性和读取能力受既有服务限制。定期抓取新梗、审核候选及自动发布尚未实现。预留以检索而非声学播放为准，检索后没有实际讲出的候选也会暂时被跳过。
- **入口**　[首批条目](../assets/knowledge/lol-culture.json)、[领域服务](../src/boxagent/domain/proactivity/lol_culture.py)、[读取与本机偏好](../src/boxagent/infrastructure/persistence/lol_culture.py)、[工具路由](../src/boxagent/application/assistant.py)、[测试](../tests/test_lol_culture.py)。

### 2026-11-23 · 赛事文化库扩充至 40 条

- **背景与问题**　用户希望继续增加比赛梗、职业名场面与聊天素材。首批十条不足以覆盖不同选手、英雄和世界赛文化。
- **实现**　在原库追加三十条，覆盖五把加里奥、一箭定江山、女枪辅助、凯南天雷、沙皇推尺、MadLife 神钩、Kingen/Ning FMVP、IG/FPX/EDG 冠军故事、MSI 与逆转故事，以及世界赛主题曲、百刀压制和团战连招等术语。每条保留比赛背景、中文别称、选手和英雄、事实摘要、使用语境、易混淆点、来源与复核日期。明确区分官方、赛事报道和社区参考来源；未核对的视频时间点仍留空，不保存歌词或虚构原话。已有冷却、最近五条去重、个人屏蔽和按需联网查询机制保持不变。
- **验证**　新增十六组典型检索检查。扩充后剑魔对应 TheShy 与 Kingen 两条，回归同时验证同条去重和不同条目的正常轮换，避免旧测试把一个英雄误当成唯一典故。全量 Python 测试 693 passed、13 skipped、149 subtests passed；Pyright 零错误，保留既有 PyAudio source-resolution 警告。本机在语音关闭、任务空闲时重启桌宠，Engine health 为 ready。
- **边界**　共四十条赛事文化资料，并非四十个纯比赛操作。视频依据可访问的官方标题、描述和文章核对，未声称完整观看；新梗定期采集、审核与自动发布仍未实现。真实麦克风和游戏内自然接梗仍待实测。
- **模型实测**　无麦克风／扬声器、临时偏好文件的真实千问 WebSocket 探针中，三次均调用 lookup_lol_culture：五把加里奥回答 Faker、2017 年半决赛及并非五局全胜；一箭定江山回答 PraY、寒冰及延缓 Duke 回防；GODS 回答 2023 年、NewJeans。探针先后修正了测试回调的事件读取和工具元数据参数，最终三项通过，未改生产语音代码或用户偏好。
- **入口**　[扩充资料](../assets/knowledge/lol-culture.json)、[来源类型校验](../src/boxagent/infrastructure/persistence/lol_culture.py)、[检索与偏好回归](../tests/test_lol_culture.py)。

### 2026-11-23 · 修复自然语音问典故时绕过资料库

- **现场证据**　events.jsonl 中用户转写为“哎，你知道五霸加里奥是什么吗？”，首答混入 S3、SKT 对 RNG、Ryu 与连赢五局；runtime/qwen/events.jsonl 同时段未调用文化工具。沙皇推尺与一剑定江山也先凭模型记忆回答错误，直到用户指出 S3 没有沙皇才首次查库。该次检索虽然首条正确，却还混入其他 Faker 事件。此前真实探针包含“先查经典库”的指示，没覆盖自然语音问法，不能据此声称普通问答已稳定查库。
- **决策与实现**　不再只依赖系统提示要求模型调用工具。在共享 TurnPreparer 中使用同一个文化服务，对明确的典故事实问题匹配标题与别称，开口前加入本轮独立、限长、带 query_id 的参考；命中唯一典故时，使用已核对 event 与 summary 构成回答，在文字和语音的 response.create 指令中要求朗读该答案，覆盖历史错误说法。补充“五霸加里奥”“一剑定江山”“沙皇推迟”等现场 ASR 别称。工具检索优先具体典故，避免共享选手名把不同比赛塞进同一回答。电竞上下文中未确认的名场面提示资料不足并澄清，搜索请求、偏好设置和普通聊天不走固定事实回答。显式查询不修改接梗冷却和个人偏好。
- **回归与实测**　回归覆盖自然问句、错误年份确认、ASR 别称、错误历史、典故唯一匹配、文字和语音创建回复时的约束、跨 Query 失效、记忆中伪造参考不被采用，以及偏好指令和普通话题不被截获。真实 WebSocket 与生产同类 AOQ 探针均使用 host_turn_control=True、正常装配工厂和 TurnPreparer；先注入“S3 打 Ryu、连赢五局”的错误历史，再原样询问五霸加里奥、沙皇推尺、一剑定江山和天使降临，不含“先查库”。两种连接均回答 2017 SKT/RNG、2023 Faker/Ruler、2016 PraY/寒冰，未知条目说明不确定并澄清，未编造 ShowMaker 或 Doinb。WebSocket 第四项最初因断言要求逐字匹配“没有可靠资料”、而模型说“没找到可靠资料”而失败，事实与不确定性均正确；AOQ 四项最终断言通过。
- **边界**　这是已识别典故事实问题的宿主约束，不是所有自然语言问题的通用事实验证器。未收录内容、未识别的 ASR 错字、多典故比较与追问仍可能需要检索或澄清。朗读由真实语音模型生成，不能声称模型永远逐字无偏差。探针关闭麦克风和扬声器，真人声学唤醒与游戏现场尚待复测。未修改声音通道、退出口令和一分钟无对话退出机制。
- **最终检查**　全量 Python 测试 696 passed、13 skipped、156 subtests passed；Pyright 零错误，保留既有 PyAudio source-resolution 警告；git diff --check 通过。在桌宠语音关闭、任务空闲时重启本机，Engine health 返回 ready。
- **入口**　[匹配与事实参考](../src/boxagent/domain/proactivity/lol_culture.py)、[本轮准备](../src/boxagent/application/turn_preparation.py)、[生产装配](../src/boxagent/bootstrap/engine.py)、[回复创建](../src/boxagent/infrastructure/runtimes/qwen/realtime.py)、[回归](../tests/test_lol_culture.py)。

### 2026-11-23 · 社区称呼、短词语境与 B 站／微博优先检索

- **背景与问题**　用户指出资料偏官方赛事，缺少“马头”“僵尸”等中文社区称呼。这类短词有普通词义和其他游戏含义，不能直接套到某位选手或粉丝身上，也不能把社区评价当作人物事实。
- **实现**　资料库由四十条增至四十三条，增加马头（TheShy 外号）、僵尸／姜丝（部分社区对其粉丝的称呼）、道长（相关社区调侃）。按社区词条与赛事报道记录含义、使用范围和误用边界，不收录未经核实的首创者、法律结果或人物评价。条目增加可选 requires_lol_context 与 allow_banter，旧条目默认行为兼容。新条目可明确查询，但不用于自动接梗；短词缺少 LoL 语境时先澄清，排除植物大战僵尸、赛恩、僵尸粉等其他话题。宿主支持短词与组合关系问句。未知 LoL 社区梗的已有搜索流程优先 bilibili.com、weibo.com 与 m.weibo.cn，仍保留无结果时的扩大检索，不改变游戏机制类问题的来源策略。
- **来源与限制**　[马头词条](https://cnmeme.wiki/entry/%E9%A9%AC%E5%A4%B4)正文可读，并链接 B 站 BV1n5YM6rE56；该视频本次只能获取索引标题与简介，直接打开返回 412，不能声称观看、取得字幕或读过评论。[2023 年赛事报道](https://csgo.5eplay.com/article/230810zdilhe)的可索引正文用于交叉核对姜丝／僵尸及道长的社区含义。微博相关公开索引可见，但没有取得微博全站数据或登录后内容。新增优先来源只改变检索顺序，不代表这些站点的正文读取服务已经接通；现有其他站点 Fetch 仍受原 Key 状态与平台访问限制影响。未建立自动抓取、未审核候选直接发布或持续训练模型的流程。
- **验证**　新增回归覆盖短词语境澄清、明确说明、组合关系、仅解释不主动接梗、冷却文件不被写入、其他僵尸话题不误触发，以及社区和游戏机制来源策略不同。真实 AOQ 使用正常工厂、宿主轮次准备、无麦克风／扬声器测试马头、僵尸、道长和无语境的僵尸：前三项解释正确，最后一项澄清语境；四项断言通过。模型有不改变事实的短句改写，不能声称逐字完全一致。真人喊话和平台视频正文仍待实测。
- **入口**　[资料](../assets/knowledge/lol-culture.json)、[语境与使用范围](../src/boxagent/domain/proactivity/lol_culture.py)、[读取校验](../src/boxagent/infrastructure/persistence/lol_culture.py)、[检索来源](../src/boxagent/domain/web/game_context.py)、[回归](../tests/test_lol_culture.py)。
- **最终检查**　697 passed、13 skipped、160 subtests passed；Pyright 零错误、既有 PyAudio source-resolution 警告一条；git diff --check 通过。本机语音关闭、任务空闲时重启桌宠，Engine health 为 ready。

### 2026-11-23 · 未知社区词的按需学习、来源笔记和到期复查

- **背景与现场证据**　用户转写“诶，你知道‘钢背兽’是什么意思吗？”，桌宠答“刚背兽就是那个皮糙肉厚、怎么打都打不死的家伙”，没有结合 LoL 社区语境找到 Bin。固定经典库和工具提示无法覆盖不断出现的外号，继续逐条手写不能解决问题。
- **实现**　在正常文字／语音共享的 TurnPreparer 中接入 CultureLearningService。已匹配的经典条目走原路径；LoL 上下文中的未知词义、人物外号及介绍类问题，提取公开词语后主动检索，无需模型决定调用工具。接入站点公开客户端搜索接口 https://yanfa.lol/api/search-index ，本次返回 387 个索引条目。只缓存标题、别称、路径、类型作为发现索引，按使用情况每天刷新，不把索引摘要直接当正文。精确别称优先，仅在唯一候选时容忍一个字的拼写差异，兼容“刚背兽／钢背兽”，无需编写 Bin 的事实映射。发现失败时复用已有百炼搜索，读取能力限于公开词条站点。
- **证据与存储边界**　新增无凭据、固定 HTTPS 域名、不跟随重定向、限大小和超时的社区正文读取器；提取文章区域，排除导航和脚本。只有读到与目标有关的正文摘录才保存，索引、搜索标题和摘要不作为已学习证据。笔记保存在本机 games/learned-culture，包含词语、短原文摘录、来源链接、查询时间和到期时间，不改共享经典库或模型权重。笔记有效期配置为七天，到期先重新查；一份来源明确提示尚未交叉核实，两份来源也只保留来源说法，不声称已验证一致或最早起源。断网可复用尚未过期的笔记。失败或超时说明未核实；取消时不提交半成品笔记。普通聊天、偏好指令、私密信息问题和明确其他游戏语境不启动这条 LoL 学习链路。
- **真实联调**　百炼对该词的第一轮搜索混入其他游戏，部分限定站点查询返回空结果，不能当作可靠学习入口。公开客户端索引发现了“电竞钢背兽”，读取 https://yanfa.lol/meme/dianjing-gangbeishou 正文后获得包含 Bin 的原文摘录。临时目录冷启动完成学习，重建无搜索服务后从磁盘复用成功。真实 AOQ 使用生产工厂、host_turn_control=True 和新的 TurnPreparer，注入之前“皮糙肉厚”的错误历史，再用日志原问句询问，回答正确指向 Bin；第二轮重建 learner 并设置 provider=None 后，仍依据本地笔记正确回答，两项断言通过。模型第二次自行加了“又是这个梗”的开头，事实保持正确，不能声称所有朗读逐字一致。探针没有开启麦克风和扬声器。本机通过同一自动链路留下钢背兽来源笔记，没有手写该事实进经典库。
- **测试与限制**　新增测试覆盖未知虚构外号学习、正文与摘要区分、重启断网复用、过期后失败不能沿用旧知识、并发复用及 Query 隔离、取消不写入、单来源标记、公开索引别称与安全路径、隐私／其他游戏／偏好排除及共享轮次装配。索引按需刷新与七天到期是配置策略，尚未经过整周实测。当前是可追溯的资料积累，非全面事实裁决；来源错误、覆盖不足、网络限制、题意和 ASR 歧义仍需澄清。未获得 B 站字幕、评论全量或微博登录后数据，也未后台爬取或自动学习私人对话。
- **入口**　[学习服务](../src/boxagent/application/culture_learning.py)、[笔记模型](../src/boxagent/domain/proactivity/learned_culture.py)、[公开索引](../src/boxagent/infrastructure/web/culture_index.py)、[正文读取](../src/boxagent/infrastructure/web/culture_pages.py)、[本地存储](../src/boxagent/infrastructure/persistence/learned_culture.py)、[回归](../tests/test_culture_learning.py)。
- **最终检查**　707 passed、13 skipped、160 subtests passed；Pyright 零错误、既有 PyAudio source-resolution 警告一条；git diff --check 通过。在语音关闭、任务空闲时重启桌宠，Engine health 返回 ready。


### 2026-11-26 · LoL 知识库适配最新 main 并合并验证

- **背景与问题**　本地 LoL 基础资料、赛事文化和按需学习基于旧目录，main 已迁移至 `src/` 并引入 Ruff 和 strict mypy。直接覆盖会丢失主干类型与工具分发改动。
- **决策与做法**　在独立 Git worktree 三方合并，保留 main 的目录结构、默认模型及既有取消任务、任务状态和桌宠动作分发，补齐新语音来源字段的类型与资料模式校验。仅提交功能源码、公开资料、测试和文档；本机密钥、学习缓存和 VRM 下载文件不在提交范围内。
- **验证与限制**　`uv run --locked ruff check`、`uv run --locked mypy` 均零诊断；Pyright 1.1.414 使用项目解释器检查零错误、零警告。完整 `uv run --locked pytest`：709 passed、13 skipped（Windows 专用传输及可选 Jev-Mem 解释器）。既有学习与语音事实约束回归通过；本次未使用真实麦克风、API Key 或抓取登录后社区内容。

### 2026-11-25 · 统一桌面、游戏与图片问答的本地视觉推理

- **实现**　两个入口使用同一视觉 worker。低负载可用 Metal MTP，重载由 CPU 起草并由原 Qwen 模型在 Metal 上完整校验。六帧照常送模，跨帧图像使用全局视觉注意力。Apple Silicon 的可选 Core ML 包可从本机相同权重重建。 [Worker](../scripts/window_summary_worker.py) · [构建方式](setup.md)
- **对照**　M3 Pro 上以 1280×720、目标 60 Hz 和 1450 次 shader 迭代模拟渲染。用同一分支的 worker 轮换加载现用包与重编译包，每类输入各计时三对，从准备好的画面到完整回复。六帧长回复中位数为 3601 和 3390 ms，单图问答为 1171 和 1127 ms。六对回复全文一致。该批样本用于合并验证。
- **验证范围**　重建包的空载和重载冒烟均通过，桌面和陪玩入口的八对回复全文一致。六帧分数序列与图形位置判断正确。首次重载回放的六帧长回复出现 5740 ms 样本，两次单图超过 11 秒。回放使用合成素材，计时截至文本完成。Ruff、strict mypy、Pyright 通过，pytest 691 项通过、13 项跳过。 [本机验收测量](../experiments/performance/2026-11-25-unified-vision/measurements.json) · [入口测试](../tests/test_context.py)

### 2026-11-25 · 修复复盘 JSON 遗漏结束括号后的重跑

- 复跑 11 月 24 日的六帧素材和提示。全局视觉路径有三条长复盘生成了完整观察和帧编号，但缺少 JSON 最外层的结束括号，触发了整次重跑。仅在补上一个 `}` 后整份 JSON 能通过校验时复用已生成的内容。 [结构化回复的现行实现](../scripts/window_summary_worker.py)
- M3 Pro 在同一轮 1450 次 shader 的模拟渲染负载下，交替跑六对请求。从六张缩略图就绪到完整回复，长复盘中位数从 3977.07 降至 2210.55 ms，最慢一条从 7007.65 降至 2469.21 ms。修复版六条均返回含观察字段的有效 JSON。三条恢复结果只添加了闭括号，其余三条长复盘和六条短复盘逐对全文一致。
- 单独更换视觉编码器的对照中，旧分块 Core ML 的短复盘中位数为 947.77 ms，全局 MLX 为 1464.57 ms。保留全局注意力。Ruff、strict mypy、Pyright 与五项格式边界验证通过，pytest 691 项通过、13 项跳过。 [复测数据](../experiments/performance/2026-11-25-unified-vision/measurements.json)

### 2026-11-25 · 《鸣潮》陪玩链路视频回放

- 在 M3 Pro 上交替运行预热后的 `1cf6e36` 和 `94f2adf`。以 5 Hz 重放六段官方预告中的探索或战斗画面和四段序章实录，经过产品的采集管道、2 Hz 采样、任务 OCR、六帧复盘提示和结果解析。模拟渲染采用 1280×720、目标 60 Hz 和 1450 次 shader 迭代。 [官方素材](https://store.steampowered.com/app/3513350/Wuthering_Waves/) · [序章实录](https://archive.org/details/absorb-echoes-uterance-of-marvel-1-wuthering-waves)
- 十对均返回六 token 的场景状态 JSON。六帧中最新一帧到返回的中位耗时从 3464.51 降至 1488.96 ms，缩短 57.02%。从本轮首帧到首次复盘 JSON 的中位耗时从 6189.57 降至 3712.24 ms，缩短 40.02%。两档均使用在前台采样时序运行的实际本地 worker。
- 单帧描述被采纳的场景数为原版 1/10、`94f2adf` 为 0/10。同一帧与提示在原版产生具体观察，`94f2adf` 回答「看不清」。两版的语音请求均为零。结果覆盖回放输入到短状态 JSON 的延迟。 [该次回放记录及后续对照](../experiments/performance/2026-11-25-vision-quality-parity/measurements.json)

### 2026-11-25 · 恢复原版画面描述，在游戏负载下校验候选词

- **回归与修复**　固定同一张含金色羽翼的画面和同一提示，两轮均复现 `94f2adf` 回答「看不清」。恢复原版 Qwen 视觉编码和语言预填充后，两轮都恢复了原版完整描述。六帧拼图恢复到原版的 1024×960，保留六个画面的位置、时间标签和 JPEG 质量。编译后的视觉编码器在该单图和一组六帧输入上的输出与原版逐元素相同。 [视觉 worker](../scripts/window_summary_worker.py) · [拼图](../src/boxagent/infrastructure/perception/wuwa.py)
- **推理**　游戏、桌面和看图问答共享同一实现。高负载时 CPU 提议后续词，Metal 上的原目标模型用当前图像和全词表重新打分。相同提示可借用前一条回复作候选，命中时跳过 CPU 状态传输，遇到分歧就从当前位置重新起草。低负载时可用 Metal MTP。复盘先用原提示自由生成，格式无法解析时才修复或重试。 [CPU 起草与校验](../scripts/wuwa_cpu_draft.py) · [格式回归](../tests/test_context.py)
- **产品链路**　在上述 M3 Pro 和相同模拟渲染参数下，两版预热后交替播放六段预告和四段序章实录。原版 `1cf6e36` 与修复版从最新帧到完整短复盘的中位数为 2679.61 和 2328.12 ms，下降 13.12%，十对均加快。从首帧开始、计入采样等待为 5489.62 和 5106.41 ms。两版均采纳两条单帧描述，全文逐对相同。四段实录另与 `94f2adf` 直接比较，该版与修复版短复盘为 1387.46 和 2208.05 ms，采纳的描述为零和两条。原版与修复版复盘期间，模拟渲染每帧服务时间的 P95 为 25.78 和 26.77 ms。 [逐段计时与输出](../experiments/performance/2026-11-25-vision-quality-parity/measurements.json)
- **固定输入**　十张实录或预告缩略图在有、无模拟渲染时各跑十对，两种条件下修复版的十条回复都与原版逐字一致。重载中位数为 660.24 和 536.27 ms。十二道有标注的六帧合成题，两版各答对八道，十二条答复全部一致。另有六组六帧合成长复盘，双方均产出完整观察 JSON 的五对全文一致，中位数由 5893.93 降至 3204.74 ms，下降 45.63%。第六组原版输出截断，修复版经格式恢复后用时 6500.41 ms。相同提示下仅启用历史候选的独立四对短、四对长观测分别缩短 7.36% 和 2.90%。CPU 矩阵投影和额外 Metal 算子在整条长回复上收益不稳定，未启用。 [样本、输出和算子对照](../experiments/performance/2026-11-25-vision-quality-parity/measurements.json)

### 2026-11-25 · 降低完整六帧复盘的预填充和格式重试耗时

- M3 Pro 上的 Qwen3.5-0.8B 在约 1100 个提示词元处原先会拆出第二批。现在常见的完整六帧提示可一次预填充。长输入的前馈层合并 gate 与 up 两次四位权重投影。格式重试仅在同一次请求、同一张图和相同词元前缀下复用注意力与循环状态。追加的文字、候选词和结束标记仍由目标模型计算。 [预填充](../scripts/wuwa_mlx_prefill.py) · [重试缓存](../scripts/wuwa_cpu_draft.py) · [请求隔离测试](../tests/test_context.py)
- Apple M3 Pro、18 GiB，在同一 1280×720 Metal 渲染器、60 Hz 目标、1450 次着色器迭代下预热并交替运行。同设置单开渲染器采集 20 次 IOKit GPU 利用率，中位数为 97.5%。四段《鸣潮》实录和六段预告各取第一份六帧复盘。与最初的 `1cf6e36` 直接比较，末帧到完整短状态的中位数从 3387.93 降至 2442.12 ms，下降 27.92%。计入采样等待从 5664.03 降至 5248.37 ms。两版十份状态文本逐字一致，均无播报请求。同期模拟渲染帧服务时间 P95 从 25.12 增至 27.07 ms。
- 同批素材另与上一版 `e1d1c9d` 配对，末帧到完整短状态从 2641.56 降至 2382.27 ms，十对均加快。六组六帧合成长复盘与上一版全文一致，中位数从 4247.60 降至 4181.24 ms，最慢一组从 8457.08 降至 6460.22 ms。独立重复四次同一重试样例，提示缓存使完整请求从 7779.19 降至 5657.93 ms。与最初原版双方均输出完整观察及帧号的五对长回复从 8536.01 降至 4304.84 ms，五对全文一致。第六组原版达到输出上限，新版用 6444.93 ms 返回完整 JSON。把这六份长回复送入各自的产品解析器，最初原版采纳零条观察，上一版和新版各采纳一条。产品另有观察字数和帧号约束。
- 与上一版固定相同图片对照，十张视频截图和十二道六帧事实题的回答均逐字一致，事实题各答对 8/12。事实题耗时中位数从 2322.08 增至 2370.22 ms。合并投影在三个模型层和六种输入长度的 8153088 个 BF16 输出元素上全部一致。验证覆盖录屏、合成输入和模拟渲染，实机游戏帧率、扬声器起播和一秒内完成长回复均未得到实测支持。 [逐例输出、时序、模拟渲染和对照方案](../experiments/performance/2026-11-25-vision-prefill-latency/measurements.json)
- **播报与边界**　原版的四项定向测试覆盖战斗切换、证据时效、重复图像和语音回执。以上十段回放的六帧结论均只有场景状态，两版均产生零条语音请求。单帧描述进入陪玩上下文。实机对局帧率和合成语音起播时间待测，完整长回复尚未达到一秒。Ruff、strict mypy、Pyright 通过，pytest 691 项通过、13 项跳过。其中 12 项在 Jev-Mem 专用环境补跑通过，另 1 项仅在 Windows 上运行。 [播报接线](../src/boxagent/bootstrap/game_companion.py) · [证据和播报测试](../tests/test_game_companion.py)
- Ruff、strict mypy 和 Pyright 通过。完整 pytest 为 691 项通过、13 项跳过，其中 12 项在 Jev-Mem 专用解释器补跑通过，另 1 项依赖 Windows。最初原版的四项定向测试验证了播报申请、播放回执和过期抑制。

### 2026-11-25 · 六帧视觉复盘提前处理格式重试

- **改动**　高负载时，GPU 一旦确认结构化首答以 Markdown 代码围栏开头，立即执行已有 JSON 格式重试。重试成功就交付原有结果。失败时，以同一画面的提示缓存和原词元预算重新生成完整首答，仅为已闭合且可解析的 JSON 去除外层围栏。M3 Pro 的长提示前馈投影按需展开原有 4 位权重，使用 MLX 的 BF16 矩阵乘。两处改动都在公共视觉 worker 内。 [格式重试](../scripts/window_summary_worker.py) · [视觉解码](../scripts/wuwa_cpu_draft.py) · [前馈投影](../scripts/wuwa_mlx_prefill.py)
- **条件**　M3 Pro、18 GiB、Qwen3.5-0.8B，同一 1280×720、目标 60 Hz、1450 次着色循环的 Metal 模拟负载。独立记录的三组负载采样中位数均为 99%。正常陪玩通过 5 Hz 录屏输入、2 Hz 应用采样。详细复盘固定每段实录的六帧、合成图 SHA-256、同一提示和 160 词元上限，分别预热三个版本，轮换测试顺序。
- **正常陪玩**　四段《鸣潮》录屏，末帧到默认回复的中位数相对最初 `1cf6e36` 为 3.08 → 2.25 秒，下降 26.8%。从首帧计时为 5.78 → 5.06 秒。另一次与上一版 `6c606f3` 配对为 2.25 → 2.25 秒，四对中 2 对加快。两轮各版均只返回相同的场景状态，播报请求为零。正常陪玩期间模拟渲染帧服务时间 P95 相对最初为 21.41 → 22.44 ms，相对上一版为 23.84 → 23.83 ms。
- **实录详细复盘**　四段中，上一版和本版都生成完整观察及帧号的三段全文一致。中位数为 5.66 → 3.68 秒，下降 35.0%。换顺序并重启各 worker 后，3 段原有有效输出全文一致，完整观察的配对中位数为 5.77 → 3.81 秒。镜头切换一段两版均触及上限并截断。原始版本允许解析 Markdown 外壳后可与本版比较的两段，中位数为 7.88 → 4.02 秒。合计四段实录和六段预告，含失败的全部请求相对上一版为 6.57 → 6.44 秒。原有四条可解析的 JSON 均逐字保留，两条完整的带围栏首答得到恢复。十段里含观察和帧号的可解析输出从 3 条增至 5 条。这批两三句长答在两版产品的字数与帧号规则下都未形成可入库观察。[逐例回复、输入哈希、时序和渲染采样](../experiments/performance/2026-11-25-vision-review-retry/measurements.json)
- **统一内存与渲染**　单独固定两版都走高负载路径，比较相同两段实录。短复盘的 MLX 活动缓冲区峰值差最大为 +65.8 MiB，长复盘峰值 1.659 → 1.659 GB。各次回复完成后的活动字节数差异至多 100 字节。四段详细复盘期间，模拟渲染单帧服务时间 P95 为 21.91 → 24.32 ms。
- **历次使用的 20 道题**　按原题、原有标注和评分器重放方向、HUD 数字、颜色，以及仅在中间某一帧出现的星形或数字。三版输入的六帧合成图逐题哈希相同，最初原版答对 14/20，上一版 14/20，本版 14/20。相对上一版有 20/20 份回答全文一致。
- **耗时波动**　十段混合素材全部尝试的 P95 为 7.44 → 8.56 秒。六组合成长答的中位数为 3.56 → 3.78 秒，其中 3 组加快。
- **核验**　六组短复盘、六组长复盘和十二道有标注的画面题，新旧输出全部逐字一致。事实题各答对 8/12，六组合成长答各有一条被产品解析器采纳。36 组长短输入、23,682,048 个 BF16 前馈层输出元素逐一相同。CPU 与 GPU 分算视觉注意力、ANE 前馈层等方案未进入实现。Ruff、strict mypy、Pyright 通过，pytest 692 项通过、13 项跳过，Jev-Mem 专用解释器补跑 12 项通过。面板构建成功，146 项面板测试通过。原版入场问候、亮点播报、回执和过期抑制的七项测试通过。实机游戏帧率、设备起播延迟以及高负载一秒内完成长答仍待验证。 [格式回退测试](../tests/test_context.py) · [原有播报链路](../src/boxagent/bootstrap/game_companion.py)

### 2026-11-25 · 本地视觉输入按原像素排布，同次复盘复用图像张量

- **实现与精度**　同一 Qwen 视觉 worker 处理桌面和游戏 RGB 图片。沿用处理器的缩放尺寸和双三次插值，用原 FP32 公式预计算 256 个像素值，并直接按照 Qwen 的空间和时间顺序排布。格式重试共享本次请求的图像张量，每次仍单独处理完整提示。七种实录或生成图像逐项比较像素、网格、掩码和词元均相同。三种大图首次预处理的中位数 25.32 → 13.42 ms，第一次格式重试 24.82 → 4.22 ms。 [实现](../scripts/vision_inputs.py) · [请求隔离测试](../tests/test_context.py)
- **陪玩回放**　M3 Pro、18 GiB，1280×720 渲染模拟器以 60 Hz 为目标，每帧 1450 次 shader 迭代。独立重载诊断的 GPU 利用率中位数为 99%。四段实录以 5 Hz 输入正常陪玩流程。末帧至默认复盘的中位数相对最初版本为 2.97 → 2.18 秒，相对上一版 `46c6266` 为 2.22 → 2.16 秒。两轮的播报请求合计为 0 次。正常陪玩期间模拟渲染帧服务时间 P95 相对上一版为 23.53 → 23.72 ms。 [计时、逐例输出哈希与渲染数据](../experiments/performance/2026-11-25-vision-image-inputs/measurements.json)
- **详细复盘**　固定四段实录及六段预告的六帧 JPEG、提示和 160 词元上限。十段全部尝试相对上一版为 6.00 → 5.94 秒，最慢一段 7.94 → 7.82 秒。10/10 份输出全文相同，带完整观察及帧引用的结果为 5 → 5，按产品的长度和帧号规则可入库的观察为 0 → 0。实录中两版都返回完整观察的 3 对为 3.82 → 3.80 秒，独立换序复测为 3.52 → 3.78 秒，长答相对上一版的加速未能稳定复现。允许解析 Markdown 外壳后，最初版与本版均完成的 2 段实录为 8.04 → 4.15 秒。
- **验证**　同一组 20 道六帧画面题，两版都答对 14 道，20 份答案全文相同。另 12 道使用不同提示的题，两版都答对 8 道。Ruff、strict mypy 和 Pyright 通过。pytest 通过 693 项，跳过 13 项。专用 Jev 环境通过 12 项，原版语音回归通过 7 项，打包脚本核对了视觉模块的内容。视觉运行环境可独立执行[逐像素校验](../tests/vision_input_parity.py)。实机游戏帧率和扬声器起播延迟仍待实测。
- **上游合并验证**　并入上游 `d3568d6` 后，五个视觉运行文件的 SHA-256 与基准测试版本相同。重新跑四段正常陪玩回放，与上一版的结果四对一致，末帧至默认状态中位数 2.31 → 2.26 秒。合并后的 Ruff、mypy、Pyright 通过，pytest 通过 719 项，跳过 13 项。

### 2026-11-25 · 按请求复用视觉特征，核验八段真实战斗录像

- 同一结构化请求在原生 Metal 解码器上重试时，只复用同一个像素张量及同一网格的视觉编码，每次仍处理完整文本提示。已确认的 Markdown 围栏会优先触发现有 JSON 重试，失败时恢复整段首答。高负载 CPU 草稿路径使用已有语言缓存，先前观察到的围栏可作为单词元候选，目标模型逐位置重新核验。原有完整候选继续用于非围栏回复。RGB 排布先连续化空间面，再复制时间面。 [公共视觉 worker](../scripts/window_summary_worker.py) · [CPU 草稿和校验](../scripts/wuwa_cpu_draft.py) · [像素排布](../scripts/vision_inputs.py)
- Apple M3 Pro、18 GiB、同一 Qwen3.5-0.8B、1280×720 Metal 渲染器、目标 60 Hz、每帧 1450 次着色循环。两份公开《鸣潮》战斗录像各取四段，另段预热。正常陪玩以 5 Hz 供帧、2 Hz 采样，固定图测试保留原版的六帧 1024×960 拼图、提示和 160 词元预算。每组交错运行，P95 采用最近秩。 [录像一](https://archive.org/details/defeat-utterance-of-marvels-1-wuthering-waves) · [录像二](https://archive.org/details/wuthering-waves-2025-05-02-08-13-23)
- 正常陪玩的末帧至默认回复中位数，相对最初 `1cf6e36` 为 3.08 → 2.32 秒，耗时减少 24.6%。相对已发布 `bfc4e75` 为 2.28 → 2.30 秒，换序复测为 2.30 → 2.29 秒。正常调度在八段里均选了六帧，其中 4/8 对的六个帧哈希全部相同。八段的默认复盘均只返回场景状态。独立的单帧描述路径两版分别采纳 4、4 条，双方均采纳的 3 段从采集到第一条可用描述为 2.39 → 1.25 秒。最初版和本版的播报事件为 0 → 0。同上一版配对期间，模拟渲染帧服务时间 P95 为 22.88 → 22.88 ms。录像涵盖持续交手，仅返回 settled 的模型判断不足以确认战斗结束。
- 六帧长答全部八次尝试相对最初为 9.20 → 6.55 秒。完整场景、观察与可识别帧号为 1/8 → 1/8。两版共同完成的 1 段为 7.26 → 3.72 秒。相对上一版的两轮中位数为 6.79 → 6.66 秒与 6.69 → 6.76 秒，全文相同各 8/8、8/8。先对同一段的两个测试顺序取平均，再对八段取中位数，候选相对上一版为 -41 ms。产品解析器认可的观察为 0 → 0。长答期间模拟渲染每帧服务时间 P95 为 19.81 → 21.91 ms。没有外部渲染、固定原生 Metal 的四段对话长答为 2.23 → 1.80 秒，双方均完成的输出为 3 对。高负载一秒内交付完整长答尚未达到。
- 独立测试仅计同图第二次生成提示的输入嵌入，原生视觉编码阶段中位数 693.00 → 2.95 ms，三段录像逐值核对输入嵌入、位置和 RoPE 偏移，并测试同尺寸换图。复用了整个语言缓存的请求已经省去了这次编码。十六道预先标注的实录题按首选项计分，最初版、上一版和候选分别答对 11、11、11 道。候选与最初版全文相同 16/16，与上一版全文相同 16/16。历史二十道题为 14/20 → 14/20，20/20 份回答全文相同。 [逐例结果、原视频校验值、计时和渲染数据](../experiments/performance/2026-11-25-vision-combat-replay/measurements.json)
- Ruff、strict mypy 和 Pyright 通过。pytest 的最终输出为 721 passed, 13 skipped in 53.48s。Jev 专用环境补跑 12 项、原版七项播报回归、视觉逐像素比较和打包检查均通过。原版已接入任务问候和战斗高光播报。录屏回放记录了播报请求，真实游戏 FPS、扬声器起播延时和不同设备上的表现待实测。 [原版陪玩装配](https://github.com/kono-dada/BoxAgent/blob/1cf6e36908bc44dbaabee0170131ce498481a323/src/boxagent/bootstrap/game_companion.py)

## 2026-11-25　保留全词表计算顺序，加速高负载六帧复盘

- 在 M3 Pro 上，只对满八词元的校验块用 Metal 的 8 × 8 矩阵指令处理 4 位仿射权重，保留原验证器的 BF16 分组、FP32 缩放和 32 路归约顺序。遇到指数跨度可能改变加法结果的小组，逐项按原顺序计算。对 162 个满八词元的实录块，矩阵路径的 321,822,720 个分数逐项相同。全部 174 块、337,715,200 个分数也完全相同。曾让短块也走矩阵核，七词元投影中位数从 16.73 增至 68.00 ms，故短块沿用原核。真实八词元块上交替计时 20 次，投影中位数为 17.54 → 8.71 ms。 [投影实现](../scripts/vision_projection.py)
- 长答出现重复词组时，以当前六帧的独立缓存做整段预测校验。每批最多 64 个词元，所有候选均须通过全词表检查且分数与次选拉开距离，任何一处不满足就继续原有短块解码。真实 MLX 缓存经命中、末段不符和分数接近三种对照后保持相同。从重载首次看到低读数时相隔 20 ms 复核。以高负载开始的复盘沿用同一路径，以低负载开始的复盘在格式重试时重新读数。早期版本同时锁定低负载，间隔两秒的四段回放从 2.71 秒升至 4.84 秒，此方案已舍弃。发布前曾测到 15.92 秒尖峰。在开发阶段人为向原路径与高负载锁定方案的格式重试注入一次 75% 读数，两段同文回复从 16.19 降至 5.87 秒。 [解码与选路](../scripts/wuwa_cpu_draft.py)
- **八段《鸣潮》实录**　M3 Pro、18 GiB、同一 Qwen3.5-0.8B 4 位模型，独立 1280 × 720 Metal 渲染器以 60 Hz 为目标、着色器 1450 次迭代。每组独立预热，长复盘均用完整六帧、1024 × 960 拼图、同一提示与 160 词元上限。对上一版 `e74b2f8`，每段先汇总正反两轮再取中位数，全部返回结果为 6.71 → 5.37 秒，减少 20.0%。两轮全文相同分别 8/8、8/8。两轮请求 P95 分别为 7.63 → 6.52 秒和 7.48 → 6.51 秒，模拟渲染单帧服务 P95 分别为 21.40 → 22.72 ms 和 21.71 → 22.78 ms。两轮均只有 1/8 段同时给出合法场景、完整观察和有效帧号，这一段为 3.80 → 3.68 秒和 3.74 → 3.62 秒。这批详细回复中产品实际采纳的观察为 0 和 0。
- **对最初版**　最初版 `1cf6e36`、上一发布版和候选版按片段交错运行。按同片配对，最初版与候选版全部长请求为 9.27 → 5.40 秒，双方同时完成并给出有效帧号的 1 段为 7.40 → 3.68 秒。正常陪玩的原生回放由末帧到默认六帧结果为 3.08 → 2.30 秒，首帧起算为 5.90 → 5.03 秒。同一批场景中，两版都有首个可采纳单帧描述的 3 段为 2.52 → 1.23 秒。与上一发布版比较，默认陪玩在两种顺序下分别为 2.35 → 2.34 秒、2.34 → 2.28 秒，按片段汇总为 2.33 → 2.30 秒。两轮默认陪玩请求 P95 分别为 2.40 → 2.47 秒、2.41 → 2.45 秒。固定相同六帧、绕过采集调度后的默认复盘为 2.19 → 2.20 秒，8/8 全文相同。八段原生回放的播报请求数是 0 和 0。原版入场问候和战斗点评的七项定向测试通过，回放记录发布回调，扬声器实际起播时间待实机测量。
- **其他输入**　六组合成长答中，双方完整且帧号有效的 5 对在两种顺序下为 3.54 → 3.66 秒和 3.65 → 3.65 秒，两轮全文相同 6/6、6/6。四段序章及六段预告在渲染负载下共十对，双方有效的 5 对为 4.31 → 4.33 秒，全文相同 10/10。四段无额外渲染、紧接上一条请求的实录中，全部返回为 2.06 → 1.95 秒，双方有效的 3 段为 2.00 → 2.02 秒，全文相同 3/4，两版都实际调用过两种解码路径。连发时有一段新版略去了第三帧起出现的两个对话选项，旧版提及但误读了文字。同一画面在外部渲染和两秒间隔两项对照中分别重现了两种全文，两版均产生过两种答复。同样四段在每次请求前留出两秒时，调用前 GPU 利用率中位数为 12.0% 和 11.0%，时间为 2.75 → 2.35 秒，全文相同 4/4。战斗事实题两版分别答对 11/16 与 11/16，历次合成题为 14/20 与 14/20。桌面编辑器和未登记游戏 HUD 的独立问答，空闲和模拟渲染负载下，两版均为 4/4。当前数据尚未达到一秒完整长答。
- **单段画面差异**　开发阶段的十段预告及序章中，九段自由回复相同，一段预告不同。核看六帧，后半段出现地毯上的生物，最后的紫色光效下仍有室内长椅。两版都推断了画面难以确认的战斗角色，新版还把最后一帧描述成转到开阔地。将该段的两版固定在高负载解码路径后全文相同，均固定在原生解码路径后全文相同。另加的三道封闭题两版均答对 3/3，其中只返回所要求的单字母分别为 2/3 和 2/3。这三道题在发现差异后选定。
- **验证**　Ruff、strict mypy、Pyright 通过。pytest 为 `723 passed, 13 skipped in 53.56s`，Jev-Mem 专用环境另通过 12 项。打包模块、原始像素、硬件投影和缓存回归均通过。 [配对输出、原始校验和及负载数据](../experiments/performance/2026-11-25-vision-matrix-verification/measurements.json)

### 2026-11-25 · 在游戏负载下复用视觉模型的预填充权重

- M3 Pro 上的六帧请求会反复展开同一组 4 位语言层权重。公共 MLX worker 现在按需保留经验证的大投影的 BF16 表示。四位原权重继续负责短输入和解码。在后续预填充检测到 macOS 内存警告、严重压力或读数不可用时，释放保留值并恢复原计算路径。 [语言预填充](../scripts/wuwa_mlx_prefill.py) · [缓存回归](../tests/vision_prefill_cache.py)
- 在 18 GiB M3 Pro 上模拟 1280 × 720、目标 60 Hz 的游戏渲染。每次仅运行一个视觉 worker。对比已发布的 `d9d4c0b` 与本次实现，使用相同 Qwen3.5-0.8B 四位权重、相同六张截图和提示，以及相同的 160 词元预算。实录独立验证集的 4/8 段双方都生成了有效场景、完整观察和帧号。就绪拼图到最终长答中位数 3.47 → 3.43 秒。重启进程、交换顺序后为 3.50 → 3.42 秒。另一组十二段中，双方完整的 7 段为 3.86 → 3.76 秒。28 段不同实录的返回文本全部相同。两版均完成详细复盘的 12 段，中位数为 3.65 → 3.57 秒。 [配对耗时、回复摘要与渲染记录](../experiments/performance/2026-11-25-vision-prefill-cache/measurements.json)
- 与最初的 `1cf6e36` 相比，八段产品原生复盘从末帧到解析完成为 3.05 → 2.19 秒。采集由产品自行调度，其中 3 段的六帧逐张相同，这几段为 3.03 → 2.13 秒。与前一发布版的正向、反向对照分别为 2.28 → 2.18 秒与 2.24 → 2.18 秒。八段中两版各采纳 4 条单帧描述，六帧观察和播报请求均为 0。双方均有可采纳单帧描述的 3 段，首次有效描述为 2.37 → 1.26 秒（最初原版 → 本版）。独立八段使用相同拼图和详细提示，原版与本版共同完成的 3 段为 7.74 → 3.23 秒。详细提示的回复按完整观察和产品实际采纳分别计数。
- 独立八段长答期间，GPU 利用率中位数为 100% → 100%（155 个采样）。正向、反向两轮中，模拟渲染单帧耗时 P95 分别为 23.30 → 23.60 ms 和 23.55 → 23.33 ms。最初原版在正向对照中的 P95 为 19.94 ms。单进程内存复测中，预热后保留的 MLX 活动内存为 684 → 1595 MiB，请求期间的峰值为 1730 → 2575 MiB，进程峰值 RSS 1648 → 1642 MiB。实测范围为本机模拟 GPU 负载，未测客户端 FPS、实体扬声器出声或其他 GPU。
- 同一独立八段六帧拼图另测纯 CPU。llama.cpp b12441 使用 Q4_K_M 文本权重和 BF16 视觉投影，整批请求的中位数为 44.90 秒，其中输入处理 43.81 秒、解码 1.18 秒。相同图片和输出预算下，本版视觉 worker 的全部请求中位数为 5.44 秒。两后端使用不同的量化和聊天模板，八段中各有 5 段与 4 段生成带帧引用的完整观察。使用原版权重的 MLX 全 CPU 对照在 120 秒预热时限内没有返回完整回复。
- 24 层共 1,773,555,712 个预填充投影值逐项一致。额外验证了缓存首次建立、复用、内存告警释放和恢复。最初原版、前一发布版和本版在 48 道视觉题上给出了相同的 48 份回答，两组实录题各答对 11/16 和 8/12，历史合成题答对 14/20。Ruff、mypy、Pyright、打包源码和输入像素核对通过，pytest 为 723 项通过、13 项跳过。Jev-Mem 专用环境另通过 12 项，最初原版的 7 项语音触发与抑制测试通过。逐例输出和测试日志保存在测量目录的 `profile_output/paired-validation.tar.gz`。

### 2026-11-25 · 重看同一张截图时复用本地视觉编码

- 本地 MLX worker 保留最近一张图的视觉特征。处理新的文本问题时，先核对网格，再对 FP32 像素张量按位比较。抽样仅用于快速排除不同图片，命中需要全量相等。每个问题仍用原提示词、完整词表和原输出预算解码。这条路径由同一 worker 中的桌面截图、原图回看和游戏画面共用。
- M3 Pro、18 GiB，720p Metal 渲染器目标 60 Hz，各组设备 GPU 利用率中位数为 99%–100%。两段《鸣潮》实录各取四个新时间点，另用一段预热。每张拼图有六帧，尺寸 1024 × 960。与上一发布版 `fee2b18` 交替测试，原图换问题的中位数从 2.14 降至 1.49 秒，原图详细追问从 3.53 降至 2.78 秒，分别八对全部更快。持续更换画面的长请求中位数为 5.65 和 5.74 秒，逐对差值的中位数小于 1 毫秒。三类请求各八份返回全文一致，新增的八道画面题两版均答对八道。
- 与最初的 `1cf6e36` 对照，真实陪玩入口从末帧到默认场景回复的中位数从 3.08 降至 2.16 秒。两版各八次均静默，自动采样有两对选中完全相同的六帧。固定拼图的长请求全部八对从 8.58 降至 5.67 秒。两版都返回合法场景、完整观察及帧引用的两对从 7.25 降至 5.67 秒，两对解析后的 JSON 一致。产品的严格解析器均未接纳这些长复盘作为可用观察。本次测量覆盖模拟渲染负载和本地模型推理，实体扬声器起播与游戏客户端 FPS 仍待实机验证。
- 用真实编码器检查了同图换词、最后一个未抽样像素元素仅改一位、空间网格变化、缓存替换和其他数据类型。逐例原文、图片哈希、语音请求数及渲染帧耗时见[测量记录](../experiments/performance/2026-11-25-vision-frame-reuse/measurements.json)。
- Ruff、strict mypy、Pyright、打包源码与视觉输入核对通过。主测试套件通过 723 项、跳过 13 项，Jev-Mem 专用环境另通过 12 项。最初原版的 7 项游戏语音触发与抑制回归通过。

### 2026-11-25 · 游戏负载下减少本地模型的词表校验耗时

- M3 Pro 上，CPU 对当前画面的 248,320 个候选词打分，保留前 128 个及其余候选的分数上界。Metal 用原目标权重校验候选。若误差范围内仍可能有其他词胜出，回到完整词表校验。该路径由游戏和桌面视觉共用，核对模型权重、CPU 权重和芯片后启用。808 个实测位置共核对 200,642,560 个分数，748 个位置省去完整投影，最终选词 808/808 一致。[目标模型校验](../scripts/vision_projection.py) · [对照测试](../tests/vision_verification_parity.py)
- M3 Pro、18 GiB，同一 720p、目标 60 Hz 的 Metal 渲染负载，设备 GPU 利用率中位数为 99%–100%。连续两段《鸣潮》录屏各取四个不同的六秒窗口，每个窗口用原尺寸六帧拼图及原 160 词元预算。相对最初 `1cf6e36`，就绪拼图到最终回复的中位数为 9.55 → 4.46 秒，8/8 段更快。含观察与帧引用的完整 JSON 从 2/8 增至 5/8，双方完整的两段为 8.57 → 4.39 秒。严格的产品解析器在两版均采纳 0 条长观察。
- 相对上一版 `d20fb93`，轮换顺序并反向重测，16 对长回复全文相同，12 对更快。全部尝试的中位数为 4.55 → 4.33 秒，P95 为 6.92 → 6.45 秒。双方完整的 10 对中位数为 3.74 → 3.68 秒。同期模拟渲染单帧服务时间 P95 为 23.48 → 24.11 ms。固定输入短复盘的 8 对全文一致，中位数 2.07 → 2.06 秒。[逐例测量](../experiments/performance/2026-11-25-vision-candidate-verification/measurements.json)
- 另用 8 段实录走产品陪玩入口。从最后一帧到默认复盘结束，最初原版为 3.12 秒，本版为 2.19 秒，从首帧起分别为 5.82 和 4.97 秒。两版各返回 8 条相同的场景结果，均未触发六帧观察入库或播报。自动采集中有 3 对逐帧相同。播报传输使用测试替身，实体扬声器的起播时间和客户端帧率仍待实机测量。
- 八道实录画面题三版均答对 8 道，历史 20 道合成题均答对 14 道，三版逐题回复全文一致。桌面时间和通用游戏 HUD 在空闲及渲染负载下另测 8 对，上一版与本版全部答对且文本一致。Ruff、strict mypy、Pyright、打包源码和像素核对通过。主测试套件 723 项通过、13 项跳过，Jev-Mem 专用环境另过 12 项，原版语音触发与抑制测试 7 项通过。

### 2026-11-26 · 游戏负载下按需复用同一画面的语言模型状态

- 同一张画面换问题时，本地 Qwen 可以复用 896 个输入词元的预填充状态。复用要求整张图的像素和网格一致，前缀词元及三轴位置也须一致。常规前台推理继续使用原 Metal 递推。进程观察到同图追问后才保留候选状态，后续问题命中时才执行额外的 FP32 状态更新。内存压力升高时恢复完整预填充。桌面和游戏共用这条路径。[实现](../scripts/wuwa_mlx_prefill.py) · [数值验证](../tests/vision_prefill_cache.py)
- M3 Pro、18 GiB，两段《鸣潮》实录各取四个不同的六秒窗口，独立画面预热。保留 1024 × 960 六帧拼图、原提示、160 词元预算和格式重试。并行运行 720p、目标 60 Hz 的 Metal 渲染器。在仅驻留一个推理进程的连续回放中，各版本的 GPU 利用率中位数均为 100%。同样八个窗口各测两轮，长复盘从拼图就绪到最终回复的中位数为最初原版 `1cf6e36` **11.05 秒**、上一版 `a595032` **5.09 秒**、本版 **4.64 秒**。相对最初原版减少 58.0%，相对上一版减少 8.8%，后两版 P95 为 8.06 和 7.16 秒。每轮原版有 2/8 段、本版有 5/8 段返回含观察和帧引用的完整 JSON。双方都完整的两段共四次对照，中位数为 10.60 → 4.64 秒。产品的严格解析器对这些长复盘均采纳 0 条观察。
- 相较上一版，将单进程改为每次连续测两张图、紧邻切换版本并反向重测时，16 对新画面有 11 对更快，逐对中位省 45 毫秒。两组各自的中位数为 4.49 → 4.81 秒。两版模型同时驻留、轮流处理相同画面时，16 对长请求为 5.67 → 5.72 秒，8 对短请求为 2.27 → 2.28 秒。在单进程连续长请求期间，模拟渲染单帧服务时间 P95 为 24.41 → 24.99 毫秒，单独渲染为 16.99 毫秒。
- 另取八张拼图，每张先生成长复盘，再问两个不同问题，两版各测两轮。夹在追问之间的新画面长答中位数为 5.48 → 6.21 秒。同图简短追问为 1.49 → 0.96 秒，详细追问为 2.89 → 2.50 秒。详细追问 P95 从 3.99 升至 5.03 秒。三项合计推理时间的中位数为 9.89 → 9.15 秒。[逐次测量、输入哈希及回复全文](../experiments/performance/2026-11-26-vision-prefix-reuse/measurements.json)
- 八段录屏另走原生陪玩入口，最初原版与本版从末帧到默认复盘结束的中位数为 3.79 → 2.46 秒，从首帧起为 6.72 → 5.14 秒。八段均只返回场景标签，两版均未采纳观察或请求播报。自动采集中 3/8 对选中完全相同的六帧。回放使用录屏供帧和测试语音传输，实体扬声器起播与客户端帧率仍待实机测量。
- 11 种提示长度下，完整计算与复用前缀的 48 个模型状态数组逐位一致。额外核对了掩码、像素、词元、三轴位置、分块及内存压力回退。上一版与本版在固定输入对照中回复全文一致。最初原版、上一版和本版的实录题均为 8/8，历史合成题均为 14/20。桌面和通用游戏 HUD 在空闲及渲染负载下的八对答案一致且正确。Ruff、strict mypy、Pyright、打包及像素核对通过。主测试 723 项通过、13 项跳过，Jev-Mem 环境另通过 12 项，最初原版的语音回归通过 7 项。

### 2026-11-26 · 语音回合并行准备

收到最终转写后，AOQ 和 WebSocket 一边留出用户补话的余量，一边准备记忆与回答上下文。准备就绪后只等待剩余时间，减少额外的串行等待。两种会话的定向回归覆盖开关和等待顺序。真实扬声器起播仍需设备测量。[语音回归](../tests/test_multihop_v2.py) · [WebSocket 实现](../src/boxagent/infrastructure/runtimes/qwen/realtime.py)

### 2026-11-27 至 2026-11-28 · 记忆面板与 macOS 桌面交互

记忆面板可查看检索起点、实际经过的边、图排序和原话补全。面板读取最后一次激活事件，查看或重放已有轨迹无需重新查询模型。大图检查的 JSONL 读取上限调整为 16 MiB，超限后重置 Worker。桌面提供独立开发签名、按需申请权限和全屏空间托盘菜单。常驻唤醒及 AOQ 在默认输入为蓝牙时优先选本地非蓝牙麦克风。回归覆盖消息上限、检索布局、托盘、签名和设备选择。A2DP 保持与全屏交互仍需实机复核。[记忆面板](../web/panel/README.md) · [记忆回归](../tests/test_memory.py) · [音频回归](../tests/test_audio_input.py) · [签名指南](macos-local-signing.md)

### 2026-11-29 · 记忆写入、会话整合与删除

自动写入使用双语关键词和按说话者区分的实体关系判定，回避只有同一说话者造成的虚高关联。会话整合验证来源并保留事实生效时间，支持按来源删除事实、主题卡和画像条目。图、向量、关键词及事实侧文件使用同一可恢复检查点。关系判断可并发分批并按原序合并。可选记忆类型缓存仅接收纯文本类型判定，内容审核错误只公开允许的服务端代码。离线回归覆盖来源、更替、检查点故障恢复、并发与错误脱敏。[整合回归](../tests/test_memory_consolidation.py) · [决策回归](../tests/test_jev_client.py) · [提取适配器回归](../tests/test_memory_write_worker.py)

### 2026-12-01 · 检索原话回钻与补全

深度读取用事实及主题卡提名来源，再按来源顺序交付原始对话。优先补同会话的相邻证据，允许来自不同说话人的提问与紧接回复一起进入候选。回归核对来源可追溯、不同作用域的隔离、已删除来源的过滤，以及只返回已证实的对话原文。固定图回放仅验证检索与证据变化，新部署的作答效果仍需单独验证。[原话补全回归](../tests/test_dialogue_support.py) · [证据核验回归](../tests/test_grounded_memory.py)

### 2026-12-06 · 记忆与桌面功能生产集成

在 `codex/memory-main-merge` 从 `origin/main` 的 `bb29a60` 集成生产记忆、语音输入、面板和配置文档，保留 #20 的视觉加速和 #21 的 LoL 知识与文化能力。生产测试采用本地模拟数据，面板的双跳轨迹改用合成夹具。关系并发、共享缓存契约、审核脱敏与检查点新增定向验证。评测工作区中的脚本和结果继续独立保存。[决策回归](../tests/test_jev_client.py) · [检查点回归](../tests/test_memory_consolidation.py) · [面板回归](../web/panel/tests/memory-activation.test.cjs)

Ruff 零诊断，strict mypy 检查 241 个文件零诊断。Pyright 默认 0 错误，报告 1 条既有 PyAudio 源码提示。指定项目解释器后零诊断。pytest 827 通过、33 跳过、164 个子测试通过，Jev 专用环境补测 32 通过、14 个子测试通过。面板 159 项通过，类型检查及生产构建通过。构建提示 Three.js 压缩前分块为 542.99 kB。独立签名后的权限延续、真实蓝牙通话和发布包启动仍待实机检查。

### 2026-12-06 · 常驻语音唤醒口令改为 coco

将本机监听口令独立为 `coco`。角色名称仍用于显示和角色设定，常驻监听继续由已有开关控制。菜单和 Onboarding 权限说明显示实际口令。面板测试 160 项通过，TypeScript 检查及生产构建通过。通过 Swift 匹配逻辑验证大小写、完整词匹配及旧口令排除。真人麦克风识别待实测。[监听入口](../web/panel/desktop/wake-word.cjs) · [面板回归](../web/panel/tests/wake-word.test.cjs)

### 2026-12-06 · 百炼正式版迁移与 Onboarding 决策校验

百炼预览版将于 2026-12-14 停服。产品默认切到按输入 Token 计费的 `decision-model`，保留源码与冻结评测显式指定模型的能力。安装版迁移已保存的预览版配置，并将待验证状态保存到 Onboarding，重启后继续显示迁移提示。模型服务页展示计费说明。Qwen 与记忆决策使用 Engine 的有效工作空间和地域配置，决策校验每次只发送一条合成问题，对权限和计费、模型不可用、限流和连接故障分别提示。关系判定沿用每批 16 问的上限，会话整合与 Embedding 另行验收。[阿里云下线公告](https://www.aliyun.com/notice/118907) · [模型服务校验](../web/panel/startup/providers.cjs) · [迁移与校验回归](../web/panel/tests/startup.test.cjs)

Ruff、strict mypy 通过。Pyright 默认零错误及 1 条既有 PyAudio 警告，指定项目解释器后零诊断。pytest 828 通过、33 跳过、164 个子测试通过。Jev SDK 补测 32 通过、14 个子测试通过。面板 174 通过，类型检查、构建及真实 Electron 双语 Onboarding 冒烟通过。供应商探测使用模拟响应，正式版真实 Workspace 权限和计费待实机验证。

### 2026-12-06 · 产品后台会话整合

默认在会话连续静默 60 秒、已有至少 6 条原话且写入队列清空后，由 DeepSeek 抽取事实与主题。原话先提交检查点。远端抽取在 Worker 锁外执行，快照和提交阶段主动让位于实时查询。流水账按作用域、会话、抽取模型、提示版本和有序来源哈希去重。提交时重验当前图中的来源，丢弃引用了失效原话的抽取结果。缺密钥或请求失败时保留原话链路，记录脱敏错误并等待下次活动。[调度与去重回归](../tests/test_session_consolidation_coordinator.py) · [删除竞态回归](../tests/test_memory_consolidation.py)

Ruff 与 strict mypy 零诊断，mypy 检查 244 个文件。Pyright 加载项目依赖后零诊断。pytest 840 通过、33 跳过、164 个子测试通过。Jev SDK 补测 32 通过、14 个子测试通过。离线回归覆盖部分与全部来源删除、语音查询让路及重启去重。长历史下同时写盘和语音读取的 P95、真实 DeepSeek 费用仍待实机验证。

### 2026-12-06 · 本地文本嵌入升级到 EmbeddingGemma 2

安装版以固定修订版准备模型，默认裁掉图像与音频权重，可在 Onboarding 选择保留完整检查点。文本查询与文档分别使用检索前缀，CPU 以 FP32 推理，经掩码均值池化及归一化生成 768 维向量。向量索引落盘记录模型标识，升级时通过可恢复事务重算向量，同时保留原图和事实、主题的来源。完整与裁剪后的同版本权重共用文本索引。[模型准备与索引迁移回归](../tests/test_embedding_gemma2.py)

Ruff 与 strict mypy 零诊断，mypy 检查 246 个文件。Pyright 加载项目依赖后零诊断。pytest 841 通过、38 跳过、164 个子测试通过。独立记忆环境补测 Jev SDK 32 项和 EmbeddingGemma 回归 6 项，全部通过。面板 176 项通过，类型检查、生产构建和双语 Electron Onboarding 冒烟通过。真实模型类的合成权重 CPU 冒烟得到有限的 768 维 FP32 向量。正式权重下载、真实记忆大库迁移耗时和跨语检索收益待实测。

### 2026-12-06 · 长期记忆的画像、事实与主题卡

长期记忆新增「画像与事实」，支持搜索三类记录、筛选事实状态、查看名称等字段的更替历史，并从详情跳到来源原话。Worker 仅展示有已发布原话支持的事实和主题卡，过滤未发布或归属不明确的引用。画像展示读取完整字段。单值字段更新后只保留支持当前值的来源。删除原话后刷新三类记录，刷新失败时先隐藏受影响项。[来源与历史回归](../tests/test_memory_consolidation.py) · [画像与删除回归](../tests/test_memory.py) · [面板回归](../web/panel/tests/memory-structured.test.cjs)

Ruff、strict mypy、使用项目解释器的 Pyright、面板类型检查和构建通过。pytest 844 通过、38 跳过、164 个子测试通过，Jev 与 EmbeddingGemma 补测 38 通过、14 个子测试通过。面板 181 项通过。Electron 使用合成数据验收中英与明暗主题、未载入来源跳转和删除刷新。真实长期使用下的显示与大型记忆库加载仍待实测。

额外运行的旧画面来源冒烟在本提交和基线 `e046fc7` 均触发同一条明暗文字颜色断言。

### 2026-12-06 · 微信连接检查与重新授权入口

在伙伴控制台「设置 → 微信连接」集中提供读取、监听和后台发送预检。连接检查使用当前 Engine 配置及本机数据，监听临时游标与正式收件隔离。发送预检核对运行中的副本与配置账号，只检查文件传输助手和空草稿。授权区复用 Onboarding 操作，普通源码宿主也可以原地准备副本、选账号、扫码、验证并启用。源码宿主保存授权时使用独立的本机加密凭据库，应用新配置前等待正在处理的通话或任务结束。[连接检查](../src/boxagent/bootstrap/wechat_onboarding.py) · [面板入口](../web/panel/src/pages/WeChatPage.tsx) · [验证](../tests/wechat/test_onboarding.py)

Ruff、mypy、Pyright（指定项目虚拟环境）、pytest、面板构建和 185 项 Node 测试通过。Electron 模拟验证了 Onboarding 与设置页各自的授权流程。重启本机 dev 后 Engine 就绪，已安装的微信副本通过客户端校验。真实账号的重新扫码与消息同步待验证。

### 2026-12-06 · 微信扫码后自动识别账号

有多个历史账号目录时，用户难以在文件选择器里判断哪个是本次登录的账号。现在默认扫码流程根据已校验微信副本实际打开的联系人和会话数据库匹配唯一账号，已经登录时也能在设置页直接选择当前账号。手动目录入口保留在高级选项。切换账号需要重新启用监听。重启 dev 后在有两份账号数据的机器上识别到一个登录账号，读取与监听检查返回缺少凭据。Ruff、mypy、Pyright（项目虚拟环境）、850 项 Python 测试、186 项 Node 测试和两条 Electron 模拟流程通过。真实扫码授权待验证。[账号识别](../src/boxagent/bootstrap/wechat_onboarding.py) · [授权流程](../web/panel/src/onboarding/WeChatSetupFlow.tsx)

Ruff、strict mypy 与指定项目解释器的 Pyright 通过。pytest 846 通过、38 跳过、164 个子测试通过。面板构建、类型检查和 182 项测试通过。Electron 合成数据冒烟覆盖中英文、明暗主题、部分检查失败与修复导航。当前本机 dev 的实际检查报告缺少读取凭据，发送预检由前置校验停止。当前账号的重新扫码和授权后的真实收发仍待验证。

### 2026-12-06 · 微信发送预检的 LLDB 启动兼容性

预检由系统 LLDB 的 Python 3.9 执行，原先导入 `core.paths` 时连带加载了产品 Python 3.12 的错误和状态模块，尚未检查输入框便退出。共享包改为按需加载原有导出。预检区分执行器启动失败和启动后未完成，详细异常保留在本地诊断中。本机 LLDB 已验证入口可在 Python 3.9 加载，微信定向测试、面板构建和 186 项 Node 测试通过。[执行器](../src/boxagent/infrastructure/wechat/executor.py) · [预检回归](../tests/wechat/test_sender.py)

Ruff、mypy、使用项目解释器的 Pyright 通过。pytest 856 通过、38 跳过、164 个子测试通过。重启后的本机端到端预检等待用户确认系统钥匙串访问。

### 2026-12-06 · 有效上下文分项查看

语音按回合安装和清理一个参考包。账本现在从该包提取已注入的记忆、环境、意图、屏幕和游戏信息，面板可逐项筛选和查看，也可展开原始参考包。当前和历史请求沿用原始条目的 Token 估算总量与过期记录。用已有账本复核参考包 #741，634 个估算 Token 分为记忆 442、环境 65、意图 33 和包封装 94。[账本回归](../tests/test_context_ledger.py) · [面板回归](../web/panel/tests/context-model.test.cjs)

Ruff、mypy、使用项目解释器的 Pyright 通过。pytest 857 通过、38 跳过、164 个子测试通过。面板构建、类型检查与 187 项测试通过。隔离 Electron 验证了当前与历史记忆、原始包回查和总量一致性。

### 2026-12-06 · 微信连接启用与监听状态

原先启用按钮在重新授权的折叠流程中，预检通过后容易误以为监听已经启动。设置页顶部现在显示引擎的实际监听状态及启用、停用或应用配置的操作。预检通过会明确提示下一步，登录与授权保留为展开式修复入口。[微信设置页](../web/panel/src/pages/WeChatPage.tsx) · [监听状态回归](../tests/test_engine.py)

Ruff、mypy、使用项目解释器的 Pyright 通过。pytest 858 通过、38 跳过、164 个子测试通过。面板构建、类型检查和 187 项测试通过。隔离 Electron 验证明暗主题、英文界面、授权、预检与启用分离、配置待应用和实际监听状态。重启本机 dev 后，引擎报告微信正在监听。

### 2026-12-06 · 微信监听开关及预检记录

微信消息监听改用开关，引擎确认监听后显示绿色。读取、监听和发送预检分别显示最近结果与检查时间，通过项使用绿色勾标。本地原子保存检查记录，按微信副本、账号与读取授权匹配。重新检查失败会更新对应结果，切换账号时旧记录不会显示。改版前只在页面内存中的结果无法恢复。[设置页](../web/panel/src/pages/WeChatPage.tsx) · [持久化回归](../web/panel/tests/startup.test.cjs)

面板构建、类型检查及 188 项测试通过。隔离 Electron 验证明暗主题、配置待应用、绿色监听开关、重开后恢复三项结果及切换账号不继承旧结果。重启本机 dev 后，引擎确认微信正在监听。

### 2026-12-07 · 在 main 工作树接回长期记忆改动

沿用现有的微信连接、上下文查看和桌面宿主，在当前 main 工作树接入后台整理及历史记录、自动准入审计、知识图谱、选择性助手记忆、任务结果和删除后的来源清理。保留英文微信设置文案和记忆引擎的兼容性回归。以后从本机 main 启动时可直接读取该工作树的 AOQ SDK。[整理队列回归](../tests/test_memory_curator.py) · [准入回归](../tests/test_memory_admission.py) · [图谱回归](../web/panel/tests/memory-knowledge-graph.test.cjs)

Ruff、mypy 和 Pyright 通过。pytest 879 项通过、45 项跳过、164 个子测试通过，Jev 环境补测 45 项和 24 个子测试通过。面板 203 项测试和构建通过。真实语音下的整理结果和麦克风回声仍需本机交互复测。

### 2026-12-07 · 通过实时语音工具结束会话

固定口令在称呼被转写成同音词时会漏判。实时语音模型现在通过对话判断用户是否明确想结束，并在当前回合调用 `end_voice_session`。宿主回执后只播一段告别，等本地音频播完再关闭麦克风和连接。删除了结束口令的正则和同音称呼表。启动语音仍由本地唤醒词处理。[语音工具](../src/boxagent/infrastructure/runtimes/qwen/realtime.py) · [关闭流程](../src/boxagent/domain/interaction/service.py)

回归覆盖工具注册、非当前回合和主动通知无法关掉语音、工具回执与告别顺序、播放结束后断开。Ruff、mypy、Pyright 均无诊断。pytest 881 项通过、45 项跳过。当前 Dev Engine 已自动重新加载，健康检查就绪。本机用户已通过麦克风试用结束语音。[生命周期回归](../tests/test_conversation.py) · [实时工具回归](../tests/test_runtime.py)

### 2026-12-07 · 复核 macOS 全屏内的桌宠小窗

全屏冒烟曾在小窗展开过渡期间读取 WindowServer，报错即使小窗随后出现在当前空间。回归改为等待原生窗口实际可见，并用窗口 ID 核对角色、小窗与普通控制台的位置。用例先打开普通控制台，再进入另一个进程的原生全屏，通过角色的鼠标事件打开小窗并输入文字。原生全屏冒烟和面板 203 项测试通过。Codex 全屏里的实体鼠标点击触发切回桌面的原因仍待现场复现。[全屏回归](../web/panel/tests/desktop-fullscreen-smoke.cjs)

### 2026-12-07 · 全屏内人物窗口接收首击

本机用户点击 Coco 人物时，macOS 先把 BoxAgent 切成前台，聊天小窗随后才出现。人物命中窗口现与其他悬浮面板一样接收后台首击，并继续禁用键盘焦点。修改限定在人物窗口的创建选项。[人物窗口](../web/panel/desktop/host.cjs)

面板 203 项测试、类型检查、构建及原生全屏冒烟通过。现有 Dev 宿主已用 `run-local.sh` 重启，Engine 就绪。自动冒烟通过渲染器送入鼠标事件，真实 Codex 全屏下的首击留在当前空间仍待复测。[全屏回归](../web/panel/tests/desktop-fullscreen-smoke.cjs)

### 2026-12-07 · 副屏告别走内部语音关闭

实机轨迹中，实时模型漏掉结束语音工具，任务补派发把「关闭语音」误交给 Codex，后续任务状态展开了聊天。在现有意图批次中增加本轮结束语音的语义判断，高置信时直接进入与 `end_voice_session` 相同的告别和断开流程。结束当前助手语音排除在桌面补派发之外。告别期间只更新人物字幕，收起的聊天小窗保持收起。[意图判断](../src/boxagent/infrastructure/memory/intent_worker.py) · [内部关闭](../src/boxagent/domain/interaction/service.py) · [小窗回归](../web/panel/tests/desktop-displays.test.cjs)

Ruff、mypy、Pyright 通过。pytest 882 项通过、45 项跳过、152 个子测试通过，面板 204 项通过。现有决策服务完成 6 条合成语句判断和 2 条补派发复核。本机 Dev 用 `run-local.sh` 重启后 Engine 与唤醒监听就绪。物理副屏下的真人语音仍待复测。

### 2026-12-07 · 统一桌宠依赖、版本和开发检查

桌宠启动和 macOS 打包原先各自依赖脚本锁文件，项目检查使用另一份锁。源码安装、启动和打包现共用 `uv.lock`。保留旧 Dev 的 PyObjC 版本和已用的 SOCKS 支持。产品版本以 `pyproject.toml` 为准，当前沿用 0.1.2，Electron 固定为原锁中的 38.8.6。根目录提供 `make dev` 和 `make check`，CI 在 main 推送和 PR 上检查面板及 VRM。[开发入口](../Makefile) · [启动回归](../tests/test_installation.py)

Ruff、mypy 和 Pyright 通过。pytest 883 项通过、45 项跳过、152 个子测试通过。面板和 VRM 构建通过，测试分别为 204 项和 45 项。验证了项目启动入口、隔离 Electron 冒烟、版本校验和打包依赖导出。完整 DMG 构建及 Windows 启动待实机验证。

### 2026-12-07 · Electron 热更新与生产 Worker 包化

开发入口由构建后启动改为接入回环地址上的 Vite。根目录 `pnpm dev` 打开控制台，`pnpm dev --desktop` 使用原开发宿主打开完整桌宠。React 热更新保留当前组件状态，开发 CSP 限定在 Vite 服务。面板和 VRM 共享根目录工作区和锁文件，安装及 CI 统一从根目录执行。

视觉摘要、记忆写入、意图 Worker 和依赖的视觉推理模块迁入 `infrastructure`。保留各自的隔离解释器及 JSONL 协议，统一从 Python 包启动；生产代码禁止引用 `scripts/`，旧 PoC 移至 `scripts/archive/`。[开发入口](../web/panel/scripts/dev.mjs) · [架构检查](../tests/test_architecture.py)

Ruff、严格 mypy 和 Pyright 通过。pytest 886 项通过、45 项跳过、152 个子测试通过。面板和 VRM 构建通过，分别通过 206 项和 45 项测试。真实 Electron 热更新保留按钮状态，隔离桌面冒烟、本地 MLX 视觉摘要及记忆 Worker 启动、意图 Worker 握手、打包源码预置均通过。专用 M3 Pro 缓存验收在本机 g16g 架构复现了 HEAD 的同一断言失败，待对应硬件验证。

### 2026-12-07 · LoL 对局性能现场采样

为复核 BoxAgent 与 LoL 同时运行时的卡顿，增加独立 macOS 采样脚本，用同一时间轴记录相关进程 CPU/RSS、系统 GPU 利用率、压缩与换页，以及屏幕总结和 LoL 陪玩的既有事件。日志采集只保留时间与有限状态位。记录同局关闭 BoxAgent、平时配置和关闭屏幕总结的对照方法。[采样脚本](../scripts/experiments/capture_game_performance.py) · [对照流程](lol-performance-capture.md)

本机无 LoL 的 30 秒检查记录了 31 个采样点，确认能读取 Engine 状态和系统计数。Ruff、mypy 和 Pyright 通过，pytest 888 项通过、45 项跳过。GPU 指标覆盖整台机器。真实对局帧率、GPU 争用和内存压力尚待对照。

实战采样发现 LoL 会改写进程参数，旧采样还把含空格的大厅路径认作对局。采样器现用系统可执行文件名区分两者，并记录语音播放事件时间。新的 120 秒采样有 103 个样本，其中 102 个识别出对局进程。旧局的两段约 16.67 ms 平均帧时间约对应 12:02:45–12:03:05，同期应用日志仅记录陪玩状态轮询。

新局虽开启屏幕总结，实际只有 8 条等待前台窗口事件，无视觉推理。独占渲染分辨率由前一局的 1920 × 1200 变为 3840 × 2160。两局均开着 BoxAgent，数据用于定位，不估算视觉开销或降帧因果。下一步需要同一场景和设置下的仅游戏基线，以及实际进入视觉推理的样本。

12:40:25–12:41:10 按体感标记加采 45 秒，24 个样本均识别出 LoL 对局进程。LoL 客户端对应分段平均帧时间从 9.04 走到 16.67 ms。LoL CPU 中位数为一个逻辑核的 146.08%，WindowServer 为 52.0%，BoxAgent 的 Electron 和 Python 分别为 5.5% 与 14.5%。整机 GPU 快照中位数 80.5%，最大 92%。无新增换出，出现 4,188 页换入。该窗口无视觉推理，未测得逐帧尾延迟或性能因果。 [对齐数据](../experiments/performance/2026-12-07-lol-live-capture/measurements.json)

### 2026-12-07 · LoL 对局数据触发悬浮球和画面观察

实战中 Riot 已有有效对局数据，macOS 前台查询曾返回加速器，可见的 LoL 独占窗口仍在主屏屏蔽层。复用 Live Client Data API 的既有轮询，有效对局状态启动悬浮球定位，关麦仍可见。屏幕总结开启时，对局开始唤醒首轮观察，后续按原间隔运行。只在已被独占游戏占用的屏幕匹配 Riot 对局进程的可见全屏窗口，普通桌面与《鸣潮》继续走原链路。

运行中的 LoL 用模拟过期前台报告验证了备用窗口定位和本地截图。已覆盖等待入局、关麦状态、屏蔽层、切出游戏和唤醒观察等回归。重启后的真实 LoL 对局中，悬浮球显示在游戏右缘，窗口层为 2147483629，游戏为 2147483628。屏幕总结从开始截图到首次返回约 6.74 秒，下一轮约 3.58 秒，均来自游戏窗口。样本为两轮，未衡量对局帧率变化。 [窗口识别](../src/boxagent/infrastructure/perception/qwen_mlx.py) · [对局信号接线](../src/boxagent/bootstrap/engine.py) · [悬浮球生命周期](../web/panel/desktop/host.cjs)

Ruff、严格 mypy 和项目 Pyright 门禁通过。定向 Pyright 检查窗口适配器与采样器无诊断。强制纳入项目门禁之外的 Engine 整文件时，HEAD 和本次均报告同一任务工厂类型诊断。pytest 890 项通过、45 项跳过、152 个子测试通过，面板 206 项通过。

### 2026-12-07 · 屏幕总结与 LoL 长帧对齐

在同一场 3840 × 2160 独占全屏 LoL 对局中持续采样 240 秒，记录 16 次总结、241 个系统样本和 229 个有效 Metal 秒级区间。将至少半个区间与截图到摘要返回重叠的 32 段判为总结期间，174 段完全不重叠，另 23 段部分重叠未用于分组。最长屏上呈现间隔超过 25 ms 的段数为 24/32、8/174，16 轮中有 13 轮出现长帧。仅保留完全落入总结窗口的样本仍为 20/23。同局帧率按每段的帧数除以时长汇总，为 53.7 FPS 和 64.3 FPS。最长呈现间隔为 174.49 和 82.72 ms。

前一局同为 4K 的 46 个无推理秒级区间，Metal 汇总约 72.3 FPS，11 段超过 25 ms，最长 117.85 ms。两局场景和悬浮球状态不同。本轮的总结区间包括截图、预处理和推理，定位出长帧集中出现的阶段，后续仍需拆分各阶段或同场景切换以区分各自开销。 [对齐数据](../experiments/performance/2026-12-07-lol-live-capture/metal-vision-comparison.json) · [帧时间图](../experiments/performance/2026-12-07-lol-live-capture/lol-vision-frame-pacing.png)

### 2026-12-07 · Dev 自动发现 Codex App Server

从普通入口重启时，临时提供的 Codex 路径未继承。PATH 指向 ChatGPT 的内层可执行文件，而配对的工具宿主位于 ChatGPT.app 的启动器目录。共享的运行时解析器新增 macOS 应用目录候选，保留显式配置、本地固定版本、插件和 PATH 的优先顺序。桌面启动将发现的成对运行时传入 Electron 和 Python 服务，缺少配对时仍可启动桌宠。 [桌面启动](../src/boxagent/bootstrap/electron_launch.py) · [配对解析](../src/boxagent/infrastructure/runtimes/codex/app_server.py)

移除环境覆盖后，本机自动发现 ChatGPT.app 自带启动器和工具宿主，并通过 App Server 初始化握手。Ruff、mypy、Pyright 和启动回归通过，pytest 895 项通过、45 项跳过、152 个子测试通过。

### 2026-12-07 · LoL 屏幕总结分段打点

同局 Metal 采样发现长帧集中在总结期间。为进一步定位，在 macOS 屏幕总结记录抓屏、Pillow 预处理、MLX 生成入口到首 token、剩余解码的 Unix 时间边界。排队、冷启动和缺少首 token 的尝试独立保留为未分配时间。保留原有模型生成路线与总结频率。对齐工具按 LoL 对局 PID 和主要呈现层生成帧率与最长可见帧间隔图，并分别统计相交和完全落入各阶段的 Metal 窗口。 [采样步骤](lol-performance-capture.md) · [对齐脚本](../scripts/experiments/align_lol_vision.py)

本机真实 MLX Worker 对一张合成画面做两轮打点，与同输入未打点摘要一致。已用历史 Metal 数据验证输入解析，用合成的时间轴验证分段图和边界计数。当时无 LoL 对局，新打点与实际游戏长帧的对齐待复测。Ruff、mypy、Pyright 通过，pytest 898 项通过、45 项跳过、152 个子测试通过。

### 2026-12-07 · 性能优化 Phase 0 采集与视觉参考

把 S1/S2/S3 场景与逐项提交门禁写入计划。现有 macOS 采样脚本支持标准场景元数据，并从 `proc_pid_rusage` 记录 Footprint、写入和唤醒计数。120 秒采样演练记录 121 个采样点，整树 RSS 与 Footprint 中位数为 491.594 和 3092.722 MiB，分别按内核 RSS 和进程 Footprint 汇总。本机接电，双屏，语音/总结关闭；检测到输入活动，且非交互 sudo 无权采集功耗。演练用于验证采集链路。S1/S2 正式基线和 S3 训练局复测待采。[计划](plans/performance-optimization-plan.md) · [原始采样与口径](../experiments/performance/2026-12-07-phase-0/measurements.json)

隔离 Electron 用主屏原生 2× 与 1024 阴影贴图采集待机、说话和招呼。独立启动两次，三种姿态的角色与阴影 RGBA 像素差异均为 0，并检查舞台边缘。原生点击测试在角色所在屏幕放置控制台，等待 WindowServer 报告控制台比角色窗口更高。标准桌面冒烟、原生层级与气泡锚点均通过。Ruff、严格 mypy 和 Pyright 通过。工作树 pytest 899 项通过、45 项跳过、152 个子测试通过，面板和 VRM 均构建成功，分别通过 206 和 45 项测试。
### 2026-12-07 · 待机补采与源码扫描单项基线

在接电双屏、语音和屏幕总结关闭的 Dev 环境补采 120.005 秒，共 121 个样本。120 个采样点的最近输入发生在采样开始后，整机 CPU/GPU 功耗因 sudo 未授权而缺测。该轮继续标为采集演练。 [待机补采](../experiments/performance/2026-12-07-phase-0-followup/measurements.json)

独立调用当前 `EngineBridge._source_snapshot`，热缓存下预热一轮、计时 16 轮、另用 Python C 调用探针计数一轮。一次扫描覆盖 267 个路径，记录 272 次 `stat`、166 次 `scandir` 和 0 次 `open` 调用，16 轮墙钟耗时中位数 3.279 ms。调用计数仅覆盖该函数的 Python 接口，可用于 Step 1 前后同条件复测。 [源码扫描单项测量](../experiments/performance/2026-12-07-source-watch-probe/measurements.json)

### 2026-12-07 · 待机功耗授权复测

在同一接电双屏环境关闭语音和屏幕总结，终端授权后采到 121 个系统快照、120 个功耗窗口。修正 `powermetrics` 的解析，按窗口取一次 CPU/GPU 读数，避免把 GPU 小节的重复值也计作样本。全段 CPU/GPU 功耗中位数为 413.5 / 171.5 mW。 [逐秒采样](../experiments/performance/2026-12-07-s1-authorized/measurements.json)

首次输入约在 118.4 秒，输入前有效系统快照 119 个，保守对齐的功耗窗口 115 个。该静置段 CPU/GPU 中位数为 411 / 171 mW，BoxAgent 进程树 RSS / Footprint 中位数为 482.250 / 3130.034 MiB。静置段略短于 120 秒正式基线门槛。Ruff、mypy、Pyright 通过，pytest 899 项通过、45 项跳过。 [功耗解析测试](../tests/test_performance_benchmark.py)

### 2026-12-07 · S1 静置 150 秒重录

接电双屏、语音与屏幕总结关闭，150.003 秒内无输入，对局样本为 0，Engine 和显示配置首尾一致。151 个快照中，BoxAgent 进程树 RSS / Footprint 中位数为 415.766 / 3101.050 MiB，桌面服务 CPU 中位数为单逻辑核的 1%，中断唤醒中位数为 9 次/秒。 [逐秒记录](../experiments/performance/2026-12-07-s1-retake/measurements.json)

150 个功耗窗口的整机 CPU / GPU 中位数为 12513 / 188 mW。CPU 从首 30 个窗口的 538 mW 升至下一组的 15112 mW，整机 Swap 净增 204.37 MiB。采集缺少同期全进程明细，无法定位额外负载。记录可作为本轮进程待机基线，整机 CPU 功耗复测时需匹配后台负载。

### 2026-12-07 · S2 办公交互采样与系统调用对齐

接电双屏，语音和总结关闭。第一轮 `powermetrics` 的 tasks 采样在第 29 个窗口提前退出。改用独立的功耗采样和两秒一次的进程 CPU 快照后，S2 重录得到 121 个系统快照和 120 个功耗窗口，整机 CPU/GPU 中位数为 1067 / 185 mW。前台记录覆盖四个应用和终端，本轮作为实际办公交互记录。固定双应用节奏与 Electron 消息 IPC 计数待补。 [逐秒记录](../experiments/performance/2026-12-07-s2-office/measurements.json)

把 `fs_usage` 原始轨迹裁到同一 120 秒窗口后，桌面服务有 42,547 次 `stat64` 与 26,062 次 `open`，其中源码目录分别占 42,390 与 26,062 次。按文件操作间隔分组得到 157 轮，每轮 271 次 `stat64`、166 次 `open`，轮间距中位数 764.5 ms。Electron 主进程记录到 242 次 `stat64`、2 次 `write`。周期与当前源码扫描吻合，可用相同采样复测扫描关闭后的文件操作。生产代码沿用当前版本。

### 2026-12-07 · S3 同局 4K 屏幕总结开关与四阶段采样

按实际对局 PID 对齐 Metal 与系统采集。在同一局、同一 3840×2160 外屏模式下，先取关闭屏幕总结的 120 秒，再取开启的 120 秒，LoL 陪玩均保持开启。两次发生全屏显示模式切换的开启样本另存作诊断。稳定对照的加权呈现 FPS 为 70.24 → 62.70，包含 >25 ms 可见帧间隔的秒级窗口为 11/118 → 27/116（9.3% → 23.3%）。最长间隔为 200.01 → 166.67 ms，整机 GPU 活跃度中位数均为 84%，两段均无新增换出。对照顺序固定，场景负载可能不同。 [原始时间轴与数据](../experiments/performance/2026-12-07-s3-vision-phases/measurements.json)

稳定开启段有 8 轮总结，抓屏、预处理、预填充至首 token、后续解码的墙钟中位数分别为 299.6、145.3、853.6、938.9 ms。与总结相交的 30 段中 19 段出现长帧，完全不相交的 86 段中 8 段出现长帧。开启段最长间隔落在预填充；完全落入预填充的样本只有 2 个，均出现长帧。秒级窗口会跨阶段，暂不按阶段分摊因果，也没有逐帧 1% Low。 [四阶段帧时间图](../experiments/performance/2026-12-07-s3-vision-phases/lol-vision-frame-pacing.png)

### 2026-12-07 · LoL 全屏悬浮球恢复

4K 独占全屏对局中，游戏识别与陪玩状态仍有效，悬浮球已处于屏蔽层上一层，但 WindowServer 报告旧窗口不在屏幕上。重新开启陪玩仍复用不可见的窗口，同层新建的临时透明面板可见。沿用现有前台游戏检测和同一份窗口列表，连续两次确认已提层的悬浮球不可见时重建一次，保留展开状态。 [窗口恢复](../web/panel/desktop/host.cjs) · [回归测试](../web/panel/tests/desktop-displays.test.cjs)

Ruff、严格 mypy、Pyright、面板构建通过。离线 pytest 899 项通过、45 项跳过、152 个子测试通过，面板测试 207 项通过。`check_electron_ui.py` 和原生陪玩交互冒烟通过，VRM 待机、说话、打招呼截图与 Phase 0 参考图逐像素一致。故障恢复逻辑已通过回归测试，真实独占全屏对局仍待复测。

### 2026-12-07 · LoL 高光优先与陪玩播报

当日产品日志有 44 次 LoL 起播回执，其中 12 次普通击杀使用同一句话，未见五杀起播。旧规则让多杀与普通击杀共用 20 秒冷却。沿用 Riot 对局事件和当前语音连接，三至五杀绕过普通冷却，同一批以最高连杀为准。高光可替换尚未播出的低优先级提醒，最多等 9 秒，用户说话与静音仍优先。普通击杀短句按实际起播轮换，并在明确时带上对手英雄。新增团灭、峡谷先锋、大龙、远古龙与抢龙播报，队伍归属仅使用接口可确认的信息。 [事件规则](../src/boxagent/domain/proactivity/lol.py) · [排队与起播回执](../src/boxagent/application/lol_companion.py)

用同一组事件回放对照提交 `3951d29` 和当前 Dev。普通击杀之后第 3 秒四杀、第 5 秒五杀，旧规则均滤掉，新规则均选中；三次普通击杀的短句从 1 种增至 3 种。该回放验证规则决策，另有测试覆盖待播替换、延迟起播和队伍归属。Dev 引擎已热重载且健康，真实对局的音频起播待复测。

验证通过 Ruff、严格 mypy、Pyright 1.1.414 和离线全量 pytest（903 项通过、45 项跳过、157 个子测试通过）。

### 2026-12-07 · 无触屏副屏人物缩放按可用空间计算

2560×1600 无触屏副屏在已保存 364% 时，角色仍因固定的桌宠 4 倍基准和 6 倍渲染上限偏小。硬件模式的 100% 改为按含动作与阴影的裁剪边界适配约八成可用宽高，上限由屏幕和聊天布局的现有边界决定。沿用统一比例和已有桌宠渲染设置。 [硬件缩放](../web/panel/desktop/displays.cjs) · [回归](../web/panel/tests/desktop-displays.test.cjs)

同一副屏保留 364% 重启 Dev 后，实际人物窗口高 1032 → 1582 px，实况截图估计人物可见高度 752 → 1193 px（47% → 75%，姿态有差异）。新截图头脚和阴影完整。面板构建与 208 项测试通过，`check_electron_ui.py` 和真实双屏冒烟通过，涵盖缩放、跨屏、拖拽及小窗和任务窗让位。普通桌宠待机、说话和招呼的角色及阴影与固定基线 RGBA 逐像素一致。

### 2026-12-07 · 硬件屏主副屏切换与名称恢复

已选硬件屏被 macOS 提升为主屏，并从通用名称 Monitor 更新为 DELL P2723QE，启动时退回普通桌宠。扩展模式下已选实体屏保持硬件舞台，不依赖主副屏顺序。通用名称恢复限同一编号且只有一个外接显示器，已知型号仍按名称匹配。重新选择当前硬件屏会保留实体屏编号并保存当前名称。 [显示识别](../web/panel/desktop/displays.cjs) · [舞台状态](../web/panel/desktop/host.cjs)

本机按原入口重启，保留 127%。恢复到 Dell 屏的 1920×1080 逻辑全屏舞台，人物窗口从普通桌宠约 215 点高恢复到 1063 点。Engine 就绪，核对了真实 3840×2160 屏幕截图。面板构建、209 项面板测试及 `check_electron_ui.py` 通过，普通桌宠三种姿态与原 RGBA 基线一致。

### 2026-12-07 · 源码扫描开关隔离 A/B

同一工作树调用真实 `EngineBridge._start` 的后台任务调度，替代 Engine 连接和事件输出，分别设置 `BOXAGENT_ENGINE_WATCH=1/0` 各跑约 12 秒。源码扫描 16 → 0 次，Python 的 `stat/scandir` 分别从 4336/2656 → 0/0，两组均没有 Engine 重启。此轮口径为独立进程的 Python 调用，待机功耗、实际系统调用、唤醒和游戏帧时间仍以整机阶段复测。 [原始计数](../experiments/performance/2026-12-07-source-watch-ab/measurements.json)

### 2026-12-07 · 源码扫描开关与待机功耗实测

同一台接电 Mac、同一扩展屏幕配置，语音、陪玩和屏幕总结关闭。用真实 Dev 先关后开源码扫描，分别取 `powermetrics` 的 120 个约一秒功耗窗口。开启 → 关闭时，CPU/GPU/ANE 合计中位数 4.911 → 5.790 W，均值 5.799 → 5.957 W。桌面服务的 CPU 中位数从单逻辑核的 2% 降至采样分辨率下的 0%，中断唤醒中位数从约 9 降至 6 次/秒。

开启段有多次输入，进程采样 87 点，关闭段 121 点。开启段合计功耗的四个 30 秒中位数为 9.271、5.973、3.438、3.255 W，负载随时间明显变化。两组仅各一次，本轮未测得可归因于关闭扫描的整机功耗下降。指标覆盖芯片的 CPU、GPU 和 ANE，不含屏幕及墙插耗电。切组后续测通过 macOS 授权运行，结束时 Dev 继续以扫描开启运行。 [逐秒功耗及原始采样位置](../experiments/performance/2026-12-07-source-watch-power/measurements.json)

### 2026-12-07 · 硬件舞台覆盖菜单栏

外屏处于硬件模式，舞台已经覆盖 2560×1600，但 WindowServer 报告其原生层级为 3，低于菜单栏的 24。进入简单全屏后及显示器重新配置时，重新应用硬件舞台层级。通过模拟同一模式下舞台降层的回归，验证刷新显示器配置能恢复舞台并保留角色命中层。 [舞台同步](../web/panel/desktop/host.cjs) · [回归测试](../web/panel/tests/desktop-displays.test.cjs)

用原 Dev 入口重启后确认引擎就绪，实际舞台仍为 2560×1600，原生层级恢复到 1000，截图顶部 30 像素显示舞台背景。面板构建和 210 项测试通过，`check_electron_ui.py` 通过，普通桌宠三种姿态与 RGBA 基线一致。原生双屏冒烟首次在等待聊天窗收起时超时，复跑通过。

### 2026-12-07 · 语音停音乐的任务漏派

两轮停音乐的转写正确，百炼首次意图判断分别给出 0.99991 和 0.99982 的操作概率。实时语音仅承诺执行，未调用 `run_task`，补派判断又低于 0.8。补充实时语音对音乐操作的调用要求，明确补派模型区分「这就帮你停了」的开工承诺、「已经停了」的结果陈述，以及停止音乐与结束当前语音的动作对象。 [语音调用指令](../src/boxagent/infrastructure/runtimes/qwen/realtime.py) · [补派判断](../src/boxagent/infrastructure/memory/intent_worker.py)

用百炼 `decision-model` 前后各回放同五个合成样例。两条明确停歌请求的补派概率由 0.5606、0.3589 升至均超过 0.9999。询问进度、声称已完成、请求关闭本轮语音三条仍低于 0.8。Dev 已热重载，实际麦克风到任务创建及音乐停止仍待实机验证。

Ruff、严格 mypy、使用项目解释器的 Pyright 1.1.414 均无诊断。离线全量 pytest 903 项通过、45 项跳过、157 个子测试通过。

### 2026-12-07 · 陪玩开关误入桌面补派

LoL 被转写成「乱入」时未命中本地开关。实时语音识别出陪玩语义并承诺开关，漏调内部工具，随后被桌面补派模型转成 `run_task`。同一会话下一次正确触发了 `set_game_companion_mode`。只补充桌面复核的排除条件，使 BoxAgent 自身陪玩开关由内部工具处理。 [补派模型指令](../src/boxagent/infrastructure/memory/intent_worker.py)

在百炼 `decision-model` 回放中，错转写样例的补派概率由 0.9956 降至 0.0018，清晰陪玩请求由 0.9998 降至 0.0121。练习模式和停音乐仍可补派，结束当前语音仍不补派，五个样例均符合预期。实际语音调用待复测。当时桌面控制报错来自 Computer Use 的内部 App Server 在返回认证状态前退出，外层 App Server 已正常启动并列出十个工具。

Ruff、严格 mypy、使用项目解释器的 Pyright 1.1.414 均无诊断。离线全量 pytest 903 项通过、45 项跳过、157 个子测试通过。

### 2026-12-07 · macOS 独立桌面操作服务启动与就绪检查

在 LoL 和音乐任务中，外层 App Server 已完成握手，原生 Computer Use 在首次读取应用时返回内部 App Server 提前退出。桌面任务现在用 LaunchServices 在后台启动已安装的 Codex Computer Use.app，并给服务和 MCP 客户端传入本次选定的 Codex CLI 目录及原生配置目录。动态桌面工具在每个任务首次操作前读取应用列表，遇到启动错误或预检超时会限次重试读取。点击和输入保持单次派发。[独立服务](../src/boxagent/infrastructure/runtimes/codex/computer_use.py) · [就绪检查](../src/boxagent/infrastructure/runtimes/codex/app_server.py) · [故障回归](../tests/test_computer_use_configuration.py)

本机在精简 PATH 下完成真实应用列表读取，当时 ChatGPT 已运行。完全退出宿主后的独立冷启动待验证。故障回归覆盖预检超时、服务提前退出、权限拒绝、窗口读取恢复以及点击结果不确定时避免重复派发。Ruff、严格 mypy、使用项目环境的 Pyright 通过。离线全量 pytest 910 项通过、45 项跳过、157 个子测试通过。

### 2026-12-08 · 连续桌面任务复用独立服务的就绪状态

12 月 7 日拍摄会话中，9 个任务返回桌面就绪超时。产品工作树按任务重置了就绪标记，并在复用 App Server 时再次调用 LaunchServices。现在只在新进程启动时打开原生服务，成功的检查跨任务有效。原生服务报启动故障、传输中断或工具 RPC 超时会使状态失效。冷启动探针及其恢复共用 8 秒配置预算；单纯的应用列表读取超时直接返回，只有明确的启动故障才触发重连。点击和输入只派发一次。[实现](../src/boxagent/infrastructure/runtimes/codex/app_server.py) · [回归](../tests/test_computer_use_configuration.py)

在本机产品工作树改前、改后各启动一个独立 App Server，各连续租用三次，每次真实调用一次只读 list_apps。日志中的就绪检查次数从 3 次降至 1 次，两次后续任务由 2 次降至 0 次，六次读取全部成功。应用列表与窗口内容均未写入测量记录。两轮实测均未出现拍摄时的超时；原生服务已运行，彻底退出 ChatGPT 后的冷启动仍待验证。[测量条件与原始计数](../experiments/performance/2026-12-08-desktop-readiness-reuse/measurements.json)

Ruff、strict mypy（259 个文件）、项目解释器下的 Pyright 1.1.414 均无诊断。全量 pytest 913 项通过、45 项跳过；桌面服务专项 13 项通过。

### 2026-12-11 · CI 检出 VRM 动作资源

PR #24 的 Ubuntu 面板任务通过面板测试后，4 个 VRM 导入用例读到 Git LFS 指针，提前报出资源缺失。面板任务现在通过 checkout 下载 LFS 内容，以便用仓库的共享动作包验证导入。[CI 配置](../.github/workflows/verify.yml) · [导入测试](../web/vrm/tests/import.test.js)。本地在 Node 22 下执行 `make check-vrm`，构建成功，45 项测试通过。

### 2026-12-11 · 保留桌宠聊天小窗避让和任务面板停靠

旧工作树里有一组桌面布局修复。放大桌宠时，聊天小窗会压到角色，窄屏上打开任务面板也可能挤动聊天小窗。将这组修复移到当前主线基线后，聊天小窗按角色的可见边框避让并沿用肩部高度，任务面板优先寻找空位，让聊天小窗留在原位。macOS 显示窗口后恢复计算出的坐标，自动选屏时按角色所在屏幕定位。[布局](../web/panel/desktop/layout.cjs) · [桌面宿主](../web/panel/desktop/host.cjs)

Node 22 下，面板 213 项测试通过，面板和 VRM 构建通过。隔离 Electron 主屏冒烟使用 341% 的 Zome 角色，验证聊天小窗与角色边框相隔 4 点，标题仍与肩部对齐。副屏位置恢复和窄屏任务面板避让由模拟测试覆盖，外接屏仍待实机复测。[布局回归](../web/panel/tests/desktop-displays.test.cjs) · [主屏冒烟](../web/panel/tests/desktop-smoke.cjs)
