# 插件开发

项目可用 Python API 向事件附加自定义摘要。将领域依赖和字段解释留在使用方，Callwatch 只提供采集窗口和回调。

## 运行示例

[批大小插件](../examples/custom_plugin.py) 给每个选中的执行段附加 `batch_size`，只计算列表长度。运行后检查 `features` 和 `events[0].batch_size`，期望结果为 3 项。示例没有开启通用参数摘要或计时。

```bash
python examples/custom_plugin.py
```

## 实现与注册

继承 [Plugin](../callwatch/events.py)，为 `feature` 选择唯一名称，通过 `EventRecorder(plugins=[BatchSizePlugin()])` 注册。打开调用流或计时时可以组合传入相应参数。

| 回调 | 时机与返回值 |
| --- | --- |
| `recording(recorder)` | 返回一个上下文管理器，在窗口开始时进入，停止时清理 |
| `on_call(frame, event)` | 进入选中的执行段后向本段的扩展字典写入摘要 |
| `describe(value)` | 开启 `metadata=True` 时参与输入、输出描述。首个非 `None` 结果优先，否则使用内置摘要 |
| `on_return(result, event)` | 正常返回或挂起时补充信息。监测到异常展开时跳过该回调，profile 回退场景可能收到 `None` |

回调在应用进程内执行。只写可 JSON 序列化的小字段，避免保留帧、原始对象或与内置字段重名。回调中的同步等待会影响实测时间。检查 `stats.errors` 判断摘要是否缺失。窗口管理和 JSON 编码失败仍可直接抛出异常。

[返回文档目录](index.md)
