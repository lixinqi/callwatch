# 从基础调用栈迁移

原有命令和 `callwatch/1` 解析器可以继续使用。引入扩展时，先在固定输入上对照同一目录范围、过滤器、深度和记录额度。

```python
def read_stacks(report):
    if report["format"] == "callwatch/1":
        return report
    return report["stacks"]
```

这段函数适用于完整 JSON。比较 `hits` 的帧链、调用位置和次数，额外字段通过 `features` 判断。若切换为局部标记，事件数可以少于基础栈命中次数。启用扩展后的 `--strict` 检查事件是否命中。

开发中的版本可能共享包版本号。复现实验时记录 Git 提交、Python 版本、实际后端与运行参数。报告协议按 [format](report-format.md) 判读，独立于软件版本。

## 从早期 PR 试用版迁移

- 计时开关由 `--watched` 改为 `--duration`。原有 `@watch`、`watch(fn)` 和 `scope="watched"` 只表达标记范围。
- Python 调用改为 `from callwatch.events import EventRecorder`，使用 `EventRecorder(duration=True)` 替换 `WatchedTimeline(watched=True)`。试用接口没有保留旧别名。
- 所有扩展 JSON 统一为 `callwatch/events-1`，按 `features` 中的 `flow`、`duration`、`metadata` 选择字段。旧版计时报告需要重新采集后再用当前 Trace 导出器。
- 文本模式只输出人类可读内容。依赖末行 JSON 的脚本需要改用 `-f json`，从同一对象读取 `stacks` 和 `events`。

[返回文档目录](index.md)
