# Python API

使用 `callwatch.recorder.Recorder` 控制采集的起止位置。例如，先在窗口外预热，再采集一批请求。

```python
from pathlib import Path

from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder

def measure(directory, function, *args):
    matcher = DirectoryMatcher([str(Path(directory).resolve())])
    recording = Recorder(matcher, fmt="json")
    recording.start()
    try:
        result = function(*args)
    finally:
        recording.stop()
    return result, recording.as_dict()
```

每次采集使用新实例。停止后再用 `as_dict()` 读取最终计数。需要写出报告时，构造实例时传入已打开的文本流 `stream`，停止后调用 `finish()`。默认输出流是标准输出。

[批处理示例](../examples/record_batch.py) 会先预热，再核对结果并写入报告。在 `batch.json` 的 `hits` 中，`summarize` 命中 1 次，`count_errors` 命中 2 次。

```bash
python examples/record_batch.py batch.json
```

## 常用配置

| 构造参数 | 行为 |
| --- | --- |
| `matcher=DirectoryMatcher([绝对路径])` | 只记录定义在指定目录下的函数，保留外层调用者 |
| `matcher=None, full=True` | 全量采集，包括标准库和第三方依赖 |
| `fmt="json"` | 使用 `finish()` 输出 JSON。默认 `text`，也可选 `oneline` |
| `io=True` | 每个函数只记录一份[输入输出元信息](report-format.md)，默认关闭。调用 `stop()` 后读取首条命中的 `hit.io`，后续栈的 `hit.io_ref` 指向首条命中的编号 |
| `dedupe=False`、`source=True` | 分别对应逐次保留和附加源码 |
| `max_hits`、`max_user_code_stack_length` | 与[命令行](cli-reference.md)相同的记录额度和深度策略 |
| `filter` | Python API 默认使用 `python`。已构建原生扩展时可以指定支持的 `c_portable` 或 `c_native` |

[返回文档目录](index.md)
