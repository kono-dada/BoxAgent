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

## 如何看结果

- `timeline.jsonl` 以约一秒的间隔记录 BoxAgent 进程、游戏进程和 WindowServer 的 CPU 与 RSS，以及全系统 GPU 读数、内存压力级别、压缩页、换页和新日志条数。CPU 以两次累计进程 CPU 时间的差计算，100% 约为一个满载逻辑核。
- `screen_summary_cycles` 来自既有的 `context.reading` 到 `context.updated` 事件。耗时包含截图与预处理，换窗被丢弃的帧可以在时间轴上看见。采集只导出事件名、时间和必要状态位。进程只导出分类、PID、PPID、CPU 和 RSS。
- IOAccelerator GPU 指标是系统级快照。GPU Helper 的 CPU 读数、角色 RSS 之和、系统 GPU 活跃率各有独立含义。Swap 重点看同一轮的增量。需要把掉帧和 GPU 队列直接对齐时，再用 Apple Instruments 的 **Game Performance / Metal System Trace**。[Apple Instruments 文档](https://developer.apple.com/documentation/xcode/analyzing-the-performance-of-your-metal-app)
- 可选：如果已经在终端为 sudo 授权，在各轮使用同样的 `--powermetrics` 选项。它会把系统 GPU、CPU 和热压力写到 `powermetrics.txt`，采集流程本身没有交互式密码提示。进程热点采样留给第二轮定向排查，以缩小采样工具本身的影响。
