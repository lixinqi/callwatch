# Python API

## 选择函数

在要分析的 Python 函数上加一行 `@watch`。它登记代码对象并返回原函数，不增加包装调用。也可以在程序入口使用 `watch(Parser.parse)` 登记已导入的方法，无需修改依赖库。只登记、未启动采集时不会安装探针。

同一代码对象的多个实例或闭包会一起命中。标记包含包装器的函数时，将 `@watch` 放在贴近需要观测的函数定义处。标记在代码对象存活期间有效，适用于当前进程的自动范围窗口。

长生命周期服务建议在窗口内显式传 `targets=[function]`。该列表独立于全局标记，空列表只保留基础栈。全局登记可通过 `from callwatch import unwatch, clear_watched` 管理。`unwatch(fn)` 撤销一个标记，`clear_watched()` 清空标记。撤销操作只影响后续窗口。运行中的自动窗口仍会接收新登记。

## 控制采集窗口

[完整示例](../examples/record_batch.py) 在窗口外预热，窗口内只处理一批数据，最后核对返回值并写出报告。

```bash
python examples/record_batch.py batch.json
```

```python
from callwatch.events import EventRecorder

def measure(function, *args):
    with EventRecorder(targets=[function], flow=True, duration=True) as recording:
        result = function(*args)
    return result, recording.as_dict()
```

每个窗口创建一个实例。上下文管理器负责 `start()` 和 `stop()`，退出后再调用 `as_dict()`，或调用 `finish()` 向构造时指定的 `stream` 写出。原始栈可从 `report["stacks"]` 获取。

| 构造参数 | 行为 |
| --- | --- |
| `EventRecorder()` | 额外计时。CLI 不传任何扩展时只采集基础栈 |
| `flow=True`、`metadata=True` | 独立选项。指定任一项或插件时，需要计时就显式传 `duration=True` |
| `matcher=DirectoryMatcher([绝对路径])` | 从 `callwatch.matcher` 导入，限定基础栈和事件的目录 |
| `targets=[fn]` | 只为本窗口的指定函数采集事件，基础栈仍使用默认用户代码范围 |
| `full=True` | 显式全量。`full`、`matcher`、`targets` 至多选择一种 |
| `native=False` | 禁用原生事件缓冲，默认使用 Python 栈过滤器 |
| `max_hits`、`max_user_code_stack_length` | 与[命令行](cli-reference.md)相同的记录额度和深度策略 |
| `plugins` | [插件](plugins.md)实例序列，默认为空 |

只想记录基础栈时，可以使用 `callwatch.recorder.Recorder`。调用 `start()` 后，用 `try/finally` 保证执行 `stop()`，再读取报告。

[返回文档目录](index.md)
