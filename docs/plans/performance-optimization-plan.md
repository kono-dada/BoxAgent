# BoxAgent 性能优化与量化验收

2026-12-07。执行顺序为 Phase 0 → Step 1–5。每个子项单独采基线、改动、复测、提交。优先提交达到同条件实测收益且通过功能门禁的子项。

## 质量和测量约束

- 保留 VRM 原生最高 2× 像素密度、`PCFSoftShadowMap` 与 1024×1024 阴影贴图、光照和脚底阴影、动画和弹簧物理精度。窗口改动前后固定模型、显示器、DPR、缩放和动作帧。对 `idle`、`speaking`、`greeting` 比较原尺寸人物和阴影像素，要求零差异或 SSIM ≥ 0.999。另验窗口边缘、拖拽、横跨显示器及气泡停靠。
- 同一台机器固定电源、显示模式、BoxAgent 开关、预热时间及操作，保存首尾状态与原始采样时间。每组 120–180 秒，窗口卸载类用例先等足配置的超时。记录按 `experiments/performance/<date>-<step>/measurements.json` 组织，原始跟踪和私有运行资料用本地路径引用。实践记录写条件、前后值与单位、变化及局限。
- RSS 和 Physical Footprint 按同一组受监测进程汇总，并标明口径和计数覆盖。整机功耗来自 `powermetrics`，整机 GPU 活跃度来自系统指标。这些数据不能用 Electron GPU Helper 的 CPU% 替代。
- 每个提交运行 `uv run --locked ruff check`、`uv run --locked mypy`、`uv run --locked pytest`、`uvx --from pyright==1.1.414 pyright` 和 Node 22 下的 `pnpm --dir web/panel build`、`pnpm --dir web/panel test`。桌面窗口和渲染改动另跑 `uv run --locked python scripts/check_electron_ui.py` 和视觉对照。

## Phase 0 · 标准场景和视觉对照

复用 `scripts/experiments/capture_game_performance.py`。指定 `--scene` 时默认采集 180 秒，输出目录打印在终端。

| 场景 | 复现方式 | 指标 |
| --- | --- | --- |
| S1 桌面待机 | BoxAgent 启动并稳定后，保持角色显示，启动采集倒计时结束后不操作。记录当时运行的其他应用。 | 各进程 CPU、RSS、Physical Footprint、两类唤醒计数率、整机 CPU/GPU 功耗。记录输入活动以检查待机条件。 |
| S2 办公交互 | 固定两个普通应用，沿固定路线移动鼠标，每 15 秒切一次窗口。记录总结与语音状态。 | S1 指标、磁盘写入字节、`stat/open` 次数、Electron Main CPU 和 IPC 次数。 |
| S3 游戏共存 | LoL 4K 训练模式，同一个地点和操作，固定画质、帧率上限、全屏模式，开启 LoL 陪玩。轮换总结开关，每种条件重复。 | Metal FPS、最慢呈现间隔、逐帧 1% Low 与 >25 ms 占比、整机 GPU%、Swap 增量。 |

```bash
uv run --locked python scripts/experiments/capture_game_performance.py baseline-idle --scene S1 --powermetrics
uv run --locked python scripts/experiments/capture_game_performance.py baseline-office --scene S2 --powermetrics
uv run --locked python scripts/experiments/capture_game_performance.py baseline-lol --scene S3 --powermetrics
```

- `--powermetrics` 使用已授权的 `sudo -n`。摘要保留退出状态和样本数，缺测记为空。需要 `stat/open` 时，在同一窗口对目标 PID 运行 `sudo fs_usage -w -f filesys -t 180 <PID>`，保存采集时长和筛选后的事件计数。S2 Electron IPC 需另采 Chromium Trace 或加带命名的计数探针，再按消息方向和场景提交对照。
- S3 同步采 Metal 呈现记录，按真实对局 PID 对齐。可在采样期间运行 `/usr/bin/metalperftrace listen --pid "$lol_pid" --json`。聚合记录可以报告“含长帧的时间桶占比”；逐帧 1% Low 和长帧占比需要 Instruments 或等价工具的原始呈现时间序列。前次同局 75% 与 4.6% 都是时间桶占比，复测需沿用同一口径。[LoL 同局性能采样](../lol-performance-capture.md)
- 固定视觉参考和候选截图。在隔离的 Electron fixture 中用生产 VRM 页面运行，测试时由 `pet.preview` 和 `pet.advance` 固定动画时钟，角色招呼动作调用生产 `pet.perform`。保存人物含阴影的原尺寸裁剪和整舞台图。

```bash
pnpm --dir web/panel build
pnpm --dir web/vrm build
BOXAGENT_VRM_BASELINE_OUT="$PWD/.runtime/checks/vrm-reference" \
  uv run --locked python scripts/check_electron_ui.py
BOXAGENT_VRM_BASELINE_OUT="$PWD/.runtime/checks/vrm-candidate" \
BOXAGENT_VRM_BASELINE_REFERENCE="$PWD/.runtime/checks/vrm-reference" \
  uv run --locked python scripts/check_electron_ui.py
```

已固化首次通过的主屏 2× 参考图以及 120 秒采样演练。演练检测到输入活动，且终端无权读取系统功耗。受控 S1/S2、实战 S3 和 S2 IPC/系统调用读数待采。[参考图与逐秒读数](../../experiments/performance/2026-12-07-phase-0/measurements.json)

## Step 1 · 后端轮询和事件日志

1. 在日常入口关闭源码定时扫描。显式 Dev 模式保留热重载，允许 `BOXAGENT_WATCH_SOURCES=1`，兼容既有 `BOXAGENT_ENGINE_WATCH` 配置。分别测窗口内的 `stat/open`、桌面服务 CPU 和唤醒。
2. 独立处理事件日志写盘。比较常驻句柄和有界批量写入，保留 JSONL 顺序、日志读取兼容性、刷新上限和关闭时 flush。复测高事件吞吐、采样期间的写盘调用及重启流程。

入口在 `src/boxagent/interfaces/desktop/engine_bridge.py` 与启动配置。

## Step 2 · 本地视觉

1. 收齐 Capture、Preprocess、MLX 到首 token、Decode 的墙钟时间。用同场 S2/S3 数据区分抓屏、CPU 预处理、排队/冷启动与模型时间。
2. 独立测图像交接。复用一次缩图，在测试中对照改前的清晰度、可见内容和输出。评估低分辨率直出、内存传递或 JPEG；耗时 CPU 处理移到 `asyncio.to_thread`。
3. 同窗口且画面低差异时跳过推理，保留换窗即更新、小幅真实变化与主动提问。复测推理次数、误跳过和摘要时效。
4. 推理 Worker 空闲约 5 分钟后优雅退出，下次按需启动。复测 Worker 缺席后的 RSS、并发请求与重启延迟。
5. 在 LoL 对局期独立试验默认暂停周期视觉。保留 `LolLiveClient` 结构化陪玩，用户主动询问画面时按需抓一帧。对照同局时间桶长帧率、最长间隔、Swap 和主动视觉的响应时间。

生产路径在 `src/boxagent/infrastructure/perception/qwen_mlx.py`、同目录 `window_summary_worker.py` 和 `src/boxagent/bootstrap/engine.py`。目标为闲置到期后视觉 Worker 进程退出，以及游戏长帧指标回落。收益以实测报告。

## Step 3 · 桌面舞台和窗口生命周期

1. 普通桌面模式评估把透明舞台收缩到角色渲染、脚底阴影和气泡锚点所需范围；硬件副屏继续用完整舞台。位置移动保持像素尺度、跨屏和全屏空间切换行为。验收原尺寸图、阴影边距、拖拽、遮挡和气泡停靠。
2. 逐类试验低频窗口隐藏约 60 秒后销毁，重开恢复有效操作状态。至少覆盖托盘菜单、任务窗、游戏 Dock、控制台和相机各自的关闭语义、重开延迟及焦点。
3. 用同一 4K 训练场景比较当前陪玩、只隐藏游戏悬浮球、再追加隐藏同屏透明舞台。保持屏幕总结设置一致，记录 WindowServer CPU 与 LoL 呈现帧时间，单独计算两次隐藏的差值。 [悬浮层对照](../lol-performance-capture.md#4k-训练模式的悬浮层对照)

入口在 `web/panel/desktop/host.cjs` 和 `layout.cjs`。复测 Electron 进程数、总 Footprint、WindowServer CPU 和系统 GPU 功耗。

## Step 4 · 鼠标与高频事件

1. 独立评估鼠标轮询在隐藏、锁屏/屏保和全屏遮挡时暂停，静止约两秒后由 100 ms 降到 500 ms。记录首次 hover 与恢复时延，验证眼神、拖拽、焦点、走动及回到桌面。
2. 独立测量高频桌面日志和位置写入，按当前事件语义做有界节流或异步化。测点击和拖拽期间 I/O、错误回退和异常退出后的位置。

入口在 `web/panel/desktop/host.cjs`。复测 Electron Main 和舞台 Renderer 的 CPU、唤醒率及整机 CPU 功耗。

## Step 5 · 子进程生命周期

1. 用进程树证据逐个审计 Codex App Server、微信执行器、意图和 Jev-Mem。先核实当前懒加载，再改仍常驻且无需保活的进程。每个 Worker 分测冷启、空闲回收、取消和重复使用。
2. 单独评估无依赖冲突的轻量 Worker 合并到 Engine。验证吞吐、事件循环阻塞、失败隔离和关停时状态。
3. 试 Jev-Mem 延迟预热时，固定模型、记忆库和首次检索输入，用新 Worker 分别采依赖加载后、编码器权重加载并预热后、图与向量索引载入后、首个语义召回后的 Physical Footprint 中位数。用阶段增量估算编码器和索引各占本轮稳定值的比例。另记固定底座、缓存及分配器残差，保留现有 1.57 GiB 作为历史总量对照。同步测首次召回延迟。

入口在 `src/boxagent/bootstrap/engine.py`、`memory.py` 和实际运行时工厂。复测启动一分钟后常驻进程数、RSS/Footprint 以及首次真实任务延迟。

## 每个子项的报告

| 指标和单位 | 改前、样本数 | 改后、样本数 | 绝对变化 / 相对变化 | 视觉或功能验收 |
| --- | --- | --- | --- | --- |
| S1 BoxAgent 进程树 RSS / Footprint（MiB） | | | | |
| S1 CPU / GPU 功耗（mW） | | | | |
| S2 目标进程写入（B/s）、唤醒（次/s） | | | | |
| S3 长帧（明确逐帧或按桶）、最大间隔（ms） | | | | |

附命令、代码提交、环境、原始来源及读数限制。缺失的读数留空并写原因。测量未达门禁的子项继续验证，保留当前运行功能。
