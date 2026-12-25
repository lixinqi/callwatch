# 报告格式与自检

## JSON 报告

使用 `-f json -o report.json` 保存报告。先确认 `format` 为 `callwatch/1`，再检查 `scope` 和 `stats.suppressed`，最后从 `hits` 读取栈和命中次数。分享报告前请检查文件路径和可选的源码内容。

机器可读的 schema 是 [callwatch-1.schema.json](../callwatch-1.schema.json)，用 JSON Schema 2020-12 写。测试会用实际 `-f json` 输出校验它。

对应的 Viba 定义是 [callwatch-1.viba](../callwatch-1.viba)，入口为 `Report`，依次展开 `Stats`、`Hit` 和 `Frame`，枚举为 `Filter` 与 `Scope`。字段名、必需项和 PID/TID 与 JSON schema 对应；数值下界、字符串长度、数组最小长度及禁止额外字段写在语义提示中，实际报告校验仍以 JSON schema 为准。

`callwatch/1` 的字段如下。未列出的字段不属于这个版本。顶层、`stats`、`hits[]`、`frames[]` 各是一层对象。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `format` | string | 固定为 `"callwatch/1"` |
| `filter` | string | 实际使用的过滤器，`"python"`、`"c_portable"` 或 `"c_native"`（`auto` 已经解析过） |
| `scope` | string | 记录范围，`"all"`、`"user-code"` 或 `"allowed-dirs"` |
| `allowed_dirs` | array of string | `scope` 为 `"allowed-dirs"` 时的绝对目录。其他范围为空数组 |
| `stats` | object | 计数，字段见 `stats` 表 |
| `hits` | array of object | 记录下来的栈，默认每个 PID/TID 下的不同栈一项，`--no-dedupe` 时每次命中一项。没有命中时为空数组 |

### `stats`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `calls` | integer，≥ 0 | 跟踪到的调用次数。有范围过滤时包含没有命中的调用 |
| `hits` | integer，≥ 0 | 命中的调用总数 |
| `unique` | integer，≥ 0 | `hits` 数组的长度（默认是 PID/TID 与不同栈组合的数量，`--no-dedupe` 时是命中记录数） |
| `suppressed` | integer，≥ 0 | 被 `--max-hits` 截掉的栈数。C 过滤器按 C 侧 key 计 |

### `hits[]`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `index` | integer，≥ 1 | 该项的编号，从 1 开始，按数组顺序递增 |
| `target` | string | 被调用的函数，`模块:限定名`。模块名为空时只有限定名 |
| `count` | integer，≥ 1 | 这个栈在对应 PID/TID 下出现的次数。`--no-dedupe` 时每项都是 1 |
| `pid` | integer，≥ 1 | 命中时所属进程的 PID；同一进程内的线程共享 PID |
| `tid` | integer，≥ 1 | 命中线程的操作系统原生 TID，对应 `threading.get_native_id()` |
| `frames` | array of object | 从最外层到最内层，至少一项。最后一项是 `target` 对应的函数 |

默认按 PID/TID 分别去重，同一帧链由两个线程执行时会产生两条 `hit`，各自的 `count` 只统计对应线程的命中。`--no-dedupe` 下每条命中仍有 `pid` 和 `tid`。本次新增字段保持 `callwatch/1` 格式标识；当前 schema 将这两项列为必需字段，旧报告可以继续由函数名栈转换函数读取，但不满足更新后的完整 schema。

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

以下文本示例省略了栈头、单行栈和汇总条目末尾的 `pid=... tid=...`；实际输出会包含真实标识。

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
