# 报告格式与自检

## JSON 报告

使用 `-f json -o report.json` 保存报告。先确认 `format` 为 `callwatch/1`，再检查 `scope` 和 `stats.suppressed`，最后从 `hits` 读取栈和命中次数。分享报告前请检查文件路径和可选的源码内容。

机器可读的 schema 是 [callwatch-1.schema.json](../callwatch-1.schema.json)，用 JSON Schema 2020-12 写。测试会用实际 `-f json` 输出校验它。

`callwatch/1` 的字段如下。未列出的字段不属于这个版本。顶层、`stats`、`hits[]`、`frames[]` 各是一层对象。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `format` | string | 固定为 `"callwatch/1"` |
| `filter` | string | 实际使用的过滤器，`"python"`、`"c_portable"` 或 `"c_native"`（`auto` 已经解析过） |
| `scope` | string | 记录范围，`"all"`、`"user-code"` 或 `"allowed-dirs"` |
| `allowed_dirs` | array of string | `scope` 为 `"allowed-dirs"` 时的绝对目录。其他范围为空数组 |
| `stats` | object | 计数，字段见 `stats` 表 |
| `hits` | array of object | 记录下来的栈，默认每个不同的栈一项，`--no-dedupe` 时每次命中一项。没有命中时为空数组 |

### `stats`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `calls` | integer，≥ 0 | 跟踪到的调用次数。有范围过滤时包含没有命中的调用 |
| `hits` | integer，≥ 0 | 命中的调用总数 |
| `unique` | integer，≥ 0 | `hits` 数组的长度（默认是不同栈的数量，`--no-dedupe` 时是命中记录数） |
| `suppressed` | integer，≥ 0 | 被 `--max-hits` 截掉的栈数。C 过滤器按 C 侧 key 计 |

### `hits[]`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `index` | integer，≥ 1 | 该项的编号，从 1 开始，按数组顺序递增 |
| `target` | string | 被调用的函数，`模块:限定名`。模块名为空时只有限定名 |
| `count` | integer，≥ 1 | 这个栈出现的次数。`--no-dedupe` 时每项都是 1 |
| `frames` | array of object | 从最外层到最内层，至少一项。最后一项是 `target` 对应的函数 |
| `io` | object，可选 | 当前采集窗口内，目标函数首次命中的输入输出元信息 |
| `io_ref` | integer，≥ 1，可选 | 同一函数在本报告中首次出现的栈编号，直接指向带 `io` 的记录 |

### `hits[].io` 与 `hits[].io_ref`

启用 `--io` 后，每个 Python 函数只采集一次。函数按代码对象的身份区分。方法的不同实例以及共享代码对象的闭包使用同一份样本，同名但代码对象不同的函数各有一份样本。即使指定 `--no-dedupe`，同一函数的后续命中也只保存 `io_ref`。

```python
def first_sample(report, hit):
    if "io_ref" in hit:
        hit = report["hits"][hit["io_ref"] - 1]
    return hit.get("io")
```

`io` 和 `io_ref` 互斥。引用只在当前报告内有效，解析前请保留原始数组顺序。

- `inputs` 以参数名索引，包含默认参数、可变参数和关键字参数。进入函数时读取，函数内的修改不会改变输入摘要。
- `outcome` 为 `return` 时，`output` 描述返回值，包括正常返回的 `NoneType`。`yield` 表示生成器或协程挂起，`output` 描述本次挂起时的值。恢复操作沿用原有采栈规则。
- 首次调用异常退出时标为 `unwind`，停止采集时尚未结束的调用标为 `incomplete`。两者都没有 `output`，不会用后续调用补齐。profile 回调通过退出位置的字节码区分这几种情况。
- 元信息包含类型名 `type`。内置字符串和字节串记录 `length`。列表、元组和字典额外记录长度和 `items`，只展开两层，每层最多 8 项。字典只取值的摘要，不保存键。
- 对已加载的 PyTorch Tensor，尽量读取具体的 `shape`、`dtype`、`device`，例如 `{"type":"Tensor","shape":[2,4],"dtype":"torch.bfloat16","device":"cpu"}`。不读取元素，不主动导入 PyTorch。
- 模块入口和类定义体省略这两个字段。关闭 `--io` 时所有记录保持原有格式。

### `frames[]`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `file` | string | 显示路径，当前目录内是相对路径，标准库是 `<stdlib>/...`，其余保持代码对象里的文件名（可能是绝对路径或 `<...>`） |
| `path` | string | 绝对路径。文件名以 `<` 开头时原样保留 |
| `line` | integer，≥ 0 | 帧当前执行到的行号。模块体入口是 0 |
| `function` | string | 显示用函数名，方法是 `Class.method`，嵌套函数是短名，模块体是 `<module>` |
| `qualname` | string | 代码对象的 `co_qualname`。旧版解释器尽量恢复方法限定名，其余使用 `co_name` |
| `module` | string | 该帧的 `__name__`，可能为空字符串 |
| `source` | string 或 null | `-s` 时是源码行，最多 200 个字符，取不到时为 `null`。没有 `-s` 时始终为 `null` |

JSON 模式下 callwatch 自己不打印横幅和汇总，但被观察程序写到 stdout 的内容不会消失。需要干净的 JSON 时用 `-o` 写到文件，或者只观察不向 stdout 输出的入口。

## 文本输出示例

`demo/deco.py` 在 `demo` 目录下。`--allowed-dirs` 指向 `demo` 时，以下运行记录到 4 个不同的栈。

```
callwatch: filter=c_native, watching calls under /repo/callwatch/demo in demo/deco.py
[1] __main__:<module>  (demo/deco.py:0)
  File "demo/deco.py", line 0, in <module>

[2] __main__:deco  (demo/deco.py:1)
  File "demo/deco.py", line 8, in <module>
  File "demo/deco.py", line 1, in deco

[3] __main__:deco.<locals>.wrapper  (demo/deco.py:2)
  File "demo/deco.py", line 13, in <module>
  File "demo/deco.py", line 2, in wrapper

[4] __main__:decorated  (demo/deco.py:8)
  File "demo/deco.py", line 13, in <module>
  File "demo/deco.py", line 3, in wrapper
  File "demo/deco.py", line 8, in decorated

callwatch: 4 unique stack(s), 4 hit(s), 15 traced call(s)
  #1      1x  __main__:<module>
  #2      1x  __main__:deco
  #3      1x  __main__:deco.<locals>.wrapper
  #4      1x  __main__:decorated
```

栈编号 `[n]` 表示第几个不同的栈。括号里是被调用函数定义的位置。栈的每一行与 traceback 的 `File "...", line ..., in ...` 相同，第一行是入口，最后一行是命中的函数。标准库里的帧显示为 `<stdlib>/...`。`traced call(s)` 的数量随解释器版本和已导入的模块变化，不必对齐。

`-f oneline` 把每个栈压成一行。第 4 个栈显示如下。

```
[4] __main__:decorated  demo/deco.py:13 <module> -> demo/deco.py:3 wrapper -> demo/deco.py:8 decorated
```

[返回文档目录](index.md)
