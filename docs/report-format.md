# 报告格式与自检

## 判断报告类型

| 运行配置 | 顶层 `format` | 读取方式 |
| --- | --- | --- |
| 基础栈，指定 `-f json` | `callwatch/1` | 直接读取 `hits` 和 `stats` |
| 启用任何扩展 | `callwatch/events-1` | 基础栈在 `stacks`，按 `features` 读取额外字段 |

扩展默认输出 JSON。显式选择 `-f text` 或 `-f oneline` 时只打印可读的栈和事件。机器分析请用 `-f json -o report.json`。用 [扩展 JSON Schema](../callwatch-events-1.schema.json) 校验时，请将它引用的基础栈 Schema 一起注册到本地校验器，参考[离线校验测试](../tests/test_event_schema.py)。

## 扩展报告

- `stacks` 为下文的基础报告。事件 `scope` 可为 `watched`、`all`、`allowed-dirs`，与基础栈的 `scope` 分开读取。
- `backend` 记录事件后端。局部回调使用 `local_c` 或 `local_python`，全局回调使用 `global_c` 或 `global_python`，兼容路径使用 `profile`。
- `pid` 为当前进程 ID。每条 `events` 包含 `id`、`thread_id`、`target`、定义文件 `file` 和起始行号 `line`。事件按进入顺序编号，从 1 开始。
- `summary` 按目标函数统计已完成的执行段数 `calls`（次）。启用计时时还累计 `duration_ns` 和 `self_ns`（ns）。

| `features` 中的名称 | 字段与计算方式 |
| --- | --- |
| `flow` | `ordinal` 为进入序号，`parent_id` 为同线程最近的已记录父事件 ID。没有该父事件时为 `null` |
| `duration` | 顶层 `clock` 为 `monotonic_ns`，`origin_ns` 为起点。事件总耗时 `duration_ns = end_ns - start_ns`，自身耗时 `self_ns` 再扣除已记录的直接子段耗时。时间单位均为 ns |
| `metadata` | `inputs` 按参数名索引，`output` 为返回摘要。可用时增加 `caller_line`（行）和异步 `task_id` |
| 插件名称 | 由项目约定，详见[插件接口](plugins.md) |

在 `sys.monitoring` 下，异常展开记录 `exception_type` 并省略 `output`。正常返回 `None` 时保留 `NoneType` 摘要。profile 回退无法可靠区分这两种退出方式。

内置摘要保存类型名，列表、元组和字典保存长度（项），字符串和字节串保存长度（字符或字节）。列表、元组与字典值最多展开 2 层，每层取前 8 项，省略字典键、原始数值和对象表示。文件路径、参数名和可选源码仍可能包含敏感信息。

### 对比前先检查数据完整性

检查事件 `stats.calls`、`events`、`suppressed`、`incomplete`（单位均为执行段）与 `errors`（按来源计次）。另查 `stacks.stats.suppressed`。停止时仍打开的事件统一带有 `incomplete: true` 标记，不提供结束时间，汇总会跳过它们。截断的报告不足以证明某个调用没有发生。

计时报告的相对开始时间为 `start_ns - origin_ns`。导出的 Chrome Trace 将 `ts`、`dur` 转为微秒（µs），跳过未完成事件。累计父子事件的总耗时会重复计算嵌套部分。

## 基础报告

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

### `frames[]`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `file` | string | 显示路径，当前目录内是相对路径，标准库是 `<stdlib>/...`，其余保持代码对象里的文件名（可能是绝对路径或 `<...>`） |
| `path` | string | 绝对路径。文件名以 `<` 开头时原样保留 |
| `line` | integer，≥ 0 | 帧当前执行到的行号。模块体入口是 0 |
| `function` | string | 显示用函数名，方法是 `Class.method`，嵌套函数是短名，模块体是 `<module>` |
| `qualname` | string | 代码对象的 `co_qualname`。没有这个属性的版本用 `co_name` |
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
