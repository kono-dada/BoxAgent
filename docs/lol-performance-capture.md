# LoL 同局性能采样

本流程用于定位开着 BoxAgent 时的 LoL 掉帧。保持同一台机器、训练模式或自定义对局、画质、分辨率、FPS 上限和窗口模式。每轮都在同一场景重复相近操作。把游戏自带的 FPS 和延迟显示打开，记下卡顿大概发生的时刻及当时的 FPS 和延迟。

## 一键采集

在 BoxAgent 的 main 工作树根目录运行。命令默认等待 10 秒再采集 60 秒，可以先切回游戏。用 `--seconds 30` 采一段更短的窗口。

```bash
uv run --locked python scripts/experiments/capture_game_performance.py game-only
uv run --locked python scripts/experiments/capture_game_performance.py boxagent-normal
uv run --locked python scripts/experiments/capture_game_performance.py screen-summary-off
```

1. **game-only**：LoL 保持运行，退出 BoxAgent，再采一轮。
2. **boxagent-normal**：用平时会卡的配置启动 BoxAgent，等应用和游戏稳定后采样。记录是否使用副屏、LoL 陪玩是否开启、3D 角色是否可见。采集会记下屏幕总结及陪玩开关的状态。
3. **screen-summary-off**：如果第 2 轮开了屏幕总结，在「设置 → 语音与桌面」点「关闭屏幕总结」。LoL 陪玩、显示位置和语音状态都按上一轮保持，重新跑同一场景。如果第 2 轮的屏幕总结已关闭，可先跳过这组，查看是否有视觉 Worker 或总结事件。

输出在打印的 `.runtime/checks/game-perf/<时间>-<标签>/`。如需定位卡顿，把同一组的 `summary.json`、`timeline.jsonl` 和游戏中观察到的 FPS、延迟及大致时间一起带上。使用自定义数据目录或日志目录时传 `--data-dir` 或 `--event-log`。

## 能调的开关

| 要验证的负载 | 对照方式 |
| --- | --- |
| 周期性本地视觉 | 设置中的「关闭屏幕总结」。关闭会停止总结 Worker，LoL 的本地对局数据读取继续。 |
| 开发态源码扫描 | 完全退出 BoxAgent 后，在同一工作树用 `BOXAGENT_ENGINE_WATCH=0 make dev` 启动。另跑一轮，保持屏幕总结状态和其他条件一致。 |
| 角色渲染与合成 | 保持屏幕总结关闭，先合上长期记忆图与控制台，记录 3D 角色是否可见。如果有副屏，再对照角色在游戏同屏与移到副屏时的情况，并注明所用显示配置。 |
| 陪玩及语音 | LoL 开关会同时影响对局读取、游戏位置轮询及同屏角色隐藏。先保持它固定。如果后续要排除语音影响，可以只用游戏侧边栏关闭麦克风或播报中的一项。 |

### 4K 训练模式的悬浮层对照

固定同一场景、窗口模式、FPS 上限、显示拓扑和屏幕总结设置。BoxAgent 各组保持 Riot 数据读取和语音状态一致，关闭聊天、任务和记忆图页面，采样期间不触发语音或字幕。除仅 LoL 基线外，每组仅改变表中窗口状态，稳定后各采 120–180 秒，交换顺序复测。

| 组别 | 游戏悬浮球 | 同屏透明舞台 |
| --- | --- | --- |
| 仅 LoL 基线 | BoxAgent 已退出 | BoxAgent 已退出 |
| 当前同屏陪玩 | 显示 | 窗口仍在，`hiddenForGame` 隐藏角色内容 |
| 仅隐藏悬浮球 | 隐藏 `gameDock` | 沿用当前状态 |
| 同时隐藏悬浮球和舞台 | 隐藏 `gameDock` | 实验入口调用 `pet.stage.hide()` |

用 WindowServer 窗口列表确认 `gameDock` 和 `pet.stage` 的可见性。记录 WindowServer CPU 中位数和 P95（以单逻辑核为 100%）、4K LoL 的呈现 FPS、最长帧间隔，以及包含 >25 ms 间隔的秒级窗口占比。有逐帧时间序列时再统计 P95/P99。分别算出隐藏悬浮球和追加隐藏舞台的差值；此前 45 秒的 WindowServer 52% 是现场观测值。实验只针对角色与游戏同屏的透明舞台。

## 把总结的四个阶段叠到帧时间图

用当前代码启动 BoxAgent，打开 LoL 陪玩和屏幕总结。在 LoL 实际进入训练对局后，从仓库根目录运行：

```bash
lol_pid="$(pgrep -x LeagueofLegends)"
capture_dir="$(mktemp -d .runtime/checks/lol-vision-XXXXXX)"
/usr/bin/metalperftrace listen --pid "$lol_pid" --json > "$capture_dir/metal.jsonl"
```

保持同一场景和画质，采几分钟后按 Ctrl+C 停止。在同一终端运行：

```bash
uv run --locked --with matplotlib python scripts/experiments/align_lol_vision.py \
  "$HOME/Library/Application Support/BoxAgent/logs/screen-summary-timing.jsonl" \
  "$capture_dir/metal.jsonl" --pid "$lol_pid" --out "$capture_dir" --plot
```

时间戳使用 Unix 秒。BoxAgent 每轮只写一条诊断记录，内容为时间边界。四段依次覆盖抓屏、Pillow 预处理、MLX 生成入口到第一个 token、其余解码。生成前的排队、Worker 冷启动和额外准备留作间隔；没有收到首 token 的尝试也不会被强行拆段。生成阶段是墙钟时间，包含 Worker 侧读图、输入准备与收尾，不能当作 Metal 核函数时间。

`vision-phase-comparison.json` 同时列出相交窗口和完全落入某阶段的窗口。一个约一秒的 Metal 窗口可以相交多个阶段；判断耗时短于采样间隔的抓屏或预处理，需要更细的 Metal System Trace。无对局 PID 或缺少新打点时脚本会报错。使用自定义数据目录时，给脚本传对应的日志路径。

## 如何看结果

- `timeline.jsonl` 以约一秒的间隔记录 BoxAgent 进程、游戏进程和 WindowServer 的 CPU 与 RSS，以及全系统 GPU 读数、内存压力级别、压缩页、换页和新日志条数。CPU 以两次累计进程 CPU 时间的差计算，100% 约为一个满载逻辑核。
- `screen_summary_cycles` 来自既有的 `context.reading` 到 `context.updated` 事件。耗时包含截图与预处理，换窗被丢弃的帧可以在时间轴上看见。采集只导出事件名、时间和必要状态位。进程只导出分类、PID、PPID、CPU 和 RSS。
- IOAccelerator GPU 指标是系统级快照。GPU Helper 的 CPU 读数、角色 RSS 之和、系统 GPU 活跃率各有独立含义。Swap 重点看同一轮的增量。需要把掉帧和 GPU 队列直接对齐时，再用 Apple Instruments 的 **Game Performance / Metal System Trace**。[Apple Instruments 文档](https://developer.apple.com/documentation/xcode/analyzing-the-performance-of-your-metal-app)
- 可选：如果已经在终端为 sudo 授权，在各轮使用同样的 `--powermetrics` 选项。它会把系统 GPU、CPU 和热压力写到 `powermetrics.txt`，采集流程本身没有交互式密码提示。进程热点采样留给第二轮定向排查，以缩小采样工具本身的影响。
