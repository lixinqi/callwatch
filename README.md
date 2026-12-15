# callwatch

启动一个 Python 程序，记录真正执行到的调用栈。

默认只记录用户代码：代码对象所在文件不在标准库、`site-packages` 或 callwatch 自身目录；user-code 帧超过 32 的栈整条跳过。范围怎么改、过滤器怎么选，分别见「记录范围」和「过滤器」。

## 用 `--watched` 采集函数耗时与顺序

不加时序选项时，沿用原有的去重调用栈和 `callwatch/1` 输出。加上 `--watched` 后，每次进入和恢复执行都生成独立事件。输出使用 JSON，推荐用 `-o` 与程序输出分开。

| 目标 | 命令 |
|---|---|
| 自动选择范围 | `python -m callwatch --watched -o events.json app.py` |
| 忽略标记，强制全量 | `python -m callwatch --watched --all -o all.json app.py` |
| 限定源文件目录 | `python -m callwatch --watched --allowed-dirs="$PWD/src" -o src.json app.py` |
| 仅记录顺序和嵌套关系 | `python -m callwatch --sequence -o order.json app.py` |

**自动范围**　没有标记时监控全部 Python 函数，包括标准库和第三方依赖。默认排除 Callwatch 自身和导入引导帧。首次执行 `@watch` 或 `watch(fn)` 后，仅保留登记后的标记函数，清除之前的临时事件并重置计数和上限。建议在程序入口先完成登记，再启动任务。只标记但没有实际调用时结果为空。显式 `--all` 和 `--allowed-dirs` 优先于自动范围，二者互斥。全量模式可能产生大量事件，特别是导入大型依赖时。

### 标记函数

在要分析的 Python 函数上加一行 `@watch`。它登记代码对象并返回原函数，不增加包装调用。也可以在程序入口使用 `watch(SomeClass.forward)` 登记已导入的方法，无需修改依赖库。只登记、未启动采集时不会安装探针。

```python
from callwatch import watch

@watch
def estimate(n):
    return sum(range(n))

@watch
def forward(n):
    return estimate(n) + 1

forward(100)
```

保存为 `example.py`，用以下命令分别查看耗时与顺序。

```bash
python -m callwatch --watched --strict -o events.json example.py
python -m callwatch.trace events.json events.trace.json
python -m callwatch --sequence -o sequence.json example.py
```

在 Python 中也可以通过上下文管理器启用。按 `self_ns` 排序时，未标记的子调用和阻塞等待都归入最近的已记录函数。定位热点时可以继续标记这些子调用。

```python
from callwatch.watched import WatchedTimeline

with WatchedTimeline() as recording:
    forward(100)

summary = recording.as_dict()["summary"]
for name, row in sorted(summary.items(), key=lambda item: -item[1]["self_ns"]):
    print(name, row["calls"], row["self_ns"] / 1e6, "ms")
```

- `--watched` 输出 `callwatch/timeline-1`，包含文件、定义行号、线程、最近已记录父事件、起止时间与自身耗时。默认不读取调用方行号或 asyncio 任务 ID，可加 `--metadata` 获取。协程和生成器每次恢复单独计一段。事件在停止时转换为 Python 字典。
- `--sequence` 等价于 `WatchedTimeline(sequence=True)`，输出 `callwatch/sequence-1`。使用相同的范围选择逻辑，记录入口顺序、嵌套关系及次数，不为每次调用读取时钟。该格式不支持按时间轴导出。
- 标记按代码对象选取，同一函数的多个实例或共享代码的闭包会一起命中。带包装装饰器时建议把 `@watch` 放在紧挨函数定义的位置。只支持 Python 函数或方法。没有命中时可通过 `--strict` 获得退出码 3。用 `--max-hits` 约束记录量，超限事件计入 `stats.suppressed`。`stats.calls` 仅统计选定范围内的调用段。
- Python 3.12+ 使用 `sys.monitoring`。全量和目录模式使用全局回调，标记模式使用局部回调，异常展开和生成器 throw 事件单独筛选。支持的 POSIX CPython 环境使用同一个 C 扩展缓冲区。JSON 的 `backend` 为 `global_c` 或 `local_c`。扩展未构建或指定 `--filter=python` 时回退到 `global_python` 或 `local_python`。无可用监听槽位或 Python 3.12 之前回退到 `profile`，仅覆盖启动线程和之后通过 threading 新建的线程。

### 可选采集项

三个选项均可单独使用，会自动启用 `--watched`。也可以与 `--watched` 同时指定。纯顺序模式 `--sequence` 不采集这些信息。

- `--metadata` 额外记录输入和返回值的类型。仅遍历内建 list、tuple、dict 的前 8 个元素，最多 2 层。字符串和字节仅记录长度，不记录字典键、原始数值或对象 repr。
- `--pytorch` 包含参数摘要，并记录 Tensor 的 shape、dtype、stride、device、logical_bytes 和 Module 实例路径。自动注册匹配的 forward 所属模块树，目录模式可追踪已注册的第三方子模块 forward。标记模式始终只保留标记函数。使用 API 时直接传入完整模型，可获得相对模型根节点的路径。共享模块保留所有候选路径。
- `--operators` 启用 PyTorch eager 算子采集，记录每个支持的算子的输入元数据和推导的逻辑工作量。单开时不启用模块路径、函数参数或返回值采集。与 `--pytorch` 组合可同时记录两类数据。两者均需安装 PyTorch。部分 PyTorch 版本在算子模式初始化时加载 Dynamo，避免将其延迟导入记入被测函数。

```bash
python -m pip install -e '.[pytorch]'
python -m callwatch --watched --pytorch -o tensors.json app.py
python -m callwatch --watched --operators -o ops.json app.py
python -m callwatch --watched --pytorch --operators --allowed-dirs="$PWD/benchmarks/inputs" -o ops.json benchmarks/run_model.py
python benchmarks/example.py forward.json
python -m callwatch.trace forward.json forward.trace.json
```

[example.py](benchmarks/example.py) 只在预热结束后观测一次前向，校验输出与未采集时完全相同。对于长时间运行的服务，建议使用下方 API 缩小采集窗口。

### 如何解读时序

时序后端由 `--filter=auto` 自动选择。时序模式不去重，`--max-hits` 限制事件数，`--max-user-code-stack-length` 限制当前线程命中的嵌套深度（时序模式默认无限制）。事件在内存中保留至输出。检查 `stats.suppressed`、`stats.errors` 和 `stats.incomplete` 后再进行对比。

- `events` 按采集入口顺序编号，`parent_id` 指向同线程最近的已记录父事件。跨线程可按 `start_ns` 对齐，时间先后不能证明队列依赖。协程和生成器按每次进入到挂起或退出分别计时，挂起期间不计入该段。Python profile 对异常退出和返回 None 均可能给出 None，不据此判断成功。
- `start_ns`、`end_ns` 使用主机单调时钟。相对时间为 `start_ns - origin_ns`。事件的 `duration_ns` 包含子调用，`self_ns` 扣除直接记录到的子事件耗时，仍含未观测的调用、等待和部分采集开销。停止时仍未返回的事件不纳入汇总。`summary` 按目标函数累计各段，嵌套和递归的 inclusive 时间不能直接相加当作总时延。
- `pid` 在报告顶层，`thread_id` 为原生线程 ID。独立工作进程需要在其内部启用采集。树内实例 ID 只在对象生命周期内有效。跨运行比较时使用模块路径和调用上下文。
- `operators` 归属于执行它的最近已记录 Python 事件。矩阵乘覆盖 ATen mm、addmm、bmm、baddbmm 的默认重载，按乘加 2 FLOPs 计。Attention 覆盖 PyTorch 函数式 SDPA，计 QK 和 PV 两次核心矩阵乘，避免重复计入内部 bmm。有掩码或因果约束时保留稠密参考值并将有效工作量置为 null。未捕获的算子不自动记作零。自定义融合、编译图、CUDA Graph 回放和设备 Kernel 需要单独验证覆盖面。
- 逻辑字节数为张量元素数乘元素大小，不代表显存占用或实际访存。函数时间是开启观测后的主机耗时，未进行 CUDA 同步或设备计时。采集程序不会读取 Tensor 数值。性能比较应另做无探针实测，见[实验与逐轮结果](benchmarks/README.md)。

### 自定义插件

```python
from callwatch.matcher import DirectoryMatcher
from callwatch.watched import Plugin, WatchedTimeline

class Phase(Plugin):
    def on_call(self, frame, event):
        event["phase"] = "verification"

with WatchedTimeline(DirectoryMatcher(["/absolute/project"]), metadata=True, plugins=[Phase()]) as trace:
    run_request()

report = trace.as_dict()
```

插件可覆盖 `describe(value)`、`on_call(frame, event)`、`on_return(result, event)`，以及采集窗口的 `recording(timeline)` 上下文。字段仅使用可 JSON 序列化的摘要，避免保存原始对象、修改时序字段或触发同步。框架无关部分见 [watched.py](callwatch/watched.py)，PyTorch 适配和计算公式分别位于 [pytorch](callwatch/pytorch/) 与 [operators](callwatch/operators/)。

## 用法

默认记录用户代码，不需要指定目录：

```
python3 -m callwatch demo/app.py
```

只记录指定目录下的代码：

```
python3 -m callwatch --allowed-dirs=/Users/bytedance/workspace/callwatch/demo demo/app.py
```

在任意目录、不安装：

```
PYTHONPATH=/Users/bytedance/workspace/callwatch \
    python3 -m callwatch --allowed-dirs=/path/to/repo /path/to/repo/script.py
```

安装成命令：

```
python3 -m pip install -e /Users/bytedance/workspace/callwatch
callwatch --allowed-dirs=/path/to/repo /path/to/repo/script.py
```

按模块运行（与 `python -m` 对应）：

```
python3 -m callwatch --allowed-dirs=/Users/bytedance/workspace/callwatch/demo_pkg -m demo_pkg.app
```

记录所有调用，包括标准库和第三方库：

```
python3 -m callwatch --all --filter=c_native demo/app.py
```

把 callwatch 自己的输出写到文件（被观察程序的 stdout 不受影响）：

```
python3 -m callwatch -o stacks.json -f json --allowed-dirs=/Users/bytedance/workspace/callwatch/demo demo/app.py
```

选项写在脚本名或 `-m` 之前；脚本名之后的参数原样传给脚本，不参与 callwatch 的解析。

## 记录范围

默认范围是 **user-code**（用户代码）：记录代码对象所在文件不在标准库、`site-packages` / `dist-packages` 或 callwatch 自身目录的调用。排除路径在启动时从 `sysconfig` 和 `site` 自动算出，用户不需要提供目录。装在 `site-packages` 里的自有包默认不算 user-code；用 `--allowed-dirs` 指过去或 `--all` 即可。

`--allowed-dirs` 换成显式的目录范围：只记录代码对象定义在这些目录下的调用。值是一组绝对路径，用 `:` 分隔：

```
python3 -m callwatch --allowed-dirs=/repo/a:/repo/b script.py
```

匹配的是被调用函数所在文件的绝对路径，不是调用点的位置。目录边界按路径分隔符判断：`/repo/a` 匹配 `/repo/a/x.py`，不匹配 `/repo/ab/x.py`。路径会做 `realpath`，尾部斜杠和符号链接都会被解析。可以重复给 `--allowed-dirs`，取并集；每一项都必须是绝对路径。

不存在或拼错的目录不会单独报错，只是里面的函数不会命中；需要“必须有命中”时用 `--strict`。

默认还会跳过包含超过 32 个 user-code 帧的栈：`--max-user-code-stack-length 32`。这个上限只数 user-code 帧，非 user-code 帧不计入；超过时整条不记录。要保留深栈就把它调大，`-1` 表示不限。

`--all` 关闭范围过滤，记录每一次调用，包括标准库和第三方库；它不能和 `--allowed-dirs` 同用。没有 glob、`@FILE`、逗号分隔这些写法，也没有排除项。

## 过滤器（filter）

| filter | 机制 | 兼容性 | 全量 40 万次调用 |
| --- | --- | --- | --- |
| 裸跑（对照） | 不加 callwatch | — | 0.033–0.038s |
| `c_native` | `sys.monitoring` + 内部 `_PyInterpreterFrame`，无帧对象物化 | 目前只支持 CPython 3.12；每个小版本单独适配 | 0.052–0.057s |
| `c_portable` | `sys.monitoring`（3.12+）或 `PyEval_SetProfile`（更早版本），只用公开 C API | 有编译器即可在各版本构建 | 0.057–0.060s |
| `python` | 纯 Python `sys.setprofile` | 所有版本，无需构建 | 0.737–0.756s |

同一台机器、CPython 3.12、20 万次循环（约 40 万次调用）、进程级计时（含解释器启动）。

`auto` 的规则：默认用户代码、`--allowed-dirs`、`--all` 三种范围都优先 `c_native`，不可用则 `c_portable`，再不行回退 `python`。范围判断在 C 过滤器里按 code 对象缓存（第一次见到 code 时问一次），所以 C 过滤器支持这三种范围；`--filter=python` 也可以。

三个过滤器只负责“这个栈是否第一次出现、出现几次”，新栈统一交给 `Recorder._on_new_stack`；`python` 过滤器把自己已经抓好的帧一起传过去，C 过滤器只传帧对象和 key。命中后的 `Hit` 构造、显示和汇总只有一份实现。

构建 C 扩展：

```
python3 -m pip install -e .
# 或者只编译到源码目录
python3 setup.py build_ext --inplace
```

扩展是 `optional=True`：没有编译器或构建失败时，`--filter=python` 仍然可用，`c_native` / `c_portable` 会在启动时报错。

C 过滤器在运行时缓冲所有新栈，结束时按显示出来的 `(文件, 行号, 函数)` 序列合并，再把次数写回；`python` 过滤器是边命中边打印的。`c_native` 和 `c_portable` 的 key 用的是代码对象地址和字节码偏移，不是源码行号，不同过滤器的去重粒度不完全一样，展示的栈数可能有差异。

## 输出

`demo/deco.py` 在 `demo` 目录下；`--allowed-dirs` 指向 `demo` 时，它记录到 4 个不同的栈：

```
callwatch: filter=c_native, watching calls under /Users/bytedance/workspace/callwatch/demo in demo/deco.py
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

方案号 `[n]` 表示第几个不同的栈；括号里是被调用函数定义的位置。栈的每一行与 traceback 的 `File "...", line ..., in ...` 相同：第一行是入口，最后一行是命中的函数。标准库里的帧显示为 `<stdlib>/...`。`traced call(s)` 的数量随解释器版本和已导入的模块变化，不必对齐。

`-f oneline` 把每个栈压成一行（下面是第 4 个栈）：

```
[4] __main__:decorated  demo/deco.py:13 <module> -> demo/deco.py:3 wrapper -> demo/deco.py:8 decorated
```

`-f json` 输出结构化结果。下面这次运行用的是 `--allowed-dirs=/Users/bytedance/workspace/callwatch/demo demo/deco.py`：

```json
{
  "format": "callwatch/1",
  "filter": "c_native",
  "scope": "allowed-dirs",
  "allowed_dirs": [
    "/Users/bytedance/workspace/callwatch/demo"
  ],
  "stats": {
    "calls": 15,
    "hits": 4,
    "unique": 4,
    "suppressed": 0
  },
  "hits": [
    {
      "index": 1,
      "target": "__main__:<module>",
      "count": 1,
      "frames": [
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 0,
          "function": "<module>",
          "qualname": "<module>",
          "module": "__main__",
          "source": null
        }
      ]
    },
    {
      "index": 2,
      "target": "__main__:deco",
      "count": 1,
      "frames": [
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 8,
          "function": "<module>",
          "qualname": "<module>",
          "module": "__main__",
          "source": null
        },
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 1,
          "function": "deco",
          "qualname": "deco",
          "module": "__main__",
          "source": null
        }
      ]
    },
    {
      "index": 3,
      "target": "__main__:deco.<locals>.wrapper",
      "count": 1,
      "frames": [
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 13,
          "function": "<module>",
          "qualname": "<module>",
          "module": "__main__",
          "source": null
        },
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 2,
          "function": "wrapper",
          "qualname": "deco.<locals>.wrapper",
          "module": "__main__",
          "source": null
        }
      ]
    },
    {
      "index": 4,
      "target": "__main__:decorated",
      "count": 1,
      "frames": [
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 13,
          "function": "<module>",
          "qualname": "<module>",
          "module": "__main__",
          "source": null
        },
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 3,
          "function": "wrapper",
          "qualname": "deco.<locals>.wrapper",
          "module": "__main__",
          "source": null
        },
        {
          "file": "demo/deco.py",
          "path": "/Users/bytedance/workspace/callwatch/demo/deco.py",
          "line": 8,
          "function": "decorated",
          "qualname": "decorated",
          "module": "__main__",
          "source": null
        }
      ]
    }
  ]
}
```

### schema

机器可读的 schema 是 [callwatch-1.schema.json](callwatch-1.schema.json)，用 JSON Schema 2020-12 写；测试会用实际 `-f json` 输出校验它。

`callwatch/1` 的字段如下；未列出的字段不属于这个版本。顶层、`stats`、`hits[]`、`frames[]` 各是一层对象。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `format` | string | 固定为 `"callwatch/1"` |
| `filter` | string | 实际使用的过滤器：`"python"`、`"c_portable"` 或 `"c_native"`（`auto` 已经解析过） |
| `scope` | string | 记录范围：`"all"`、`"user-code"` 或 `"allowed-dirs"` |
| `allowed_dirs` | array of string | `scope` 为 `"allowed-dirs"` 时的绝对目录；其他范围为空数组 |
| `stats` | object | 计数，字段见 `stats` 表 |
| `hits` | array of object | 记录下来的栈：默认每个不同的栈一项，`--no-dedupe` 时每次命中一项；没有命中时为空数组 |

`stats`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `calls` | integer，≥ 0 | 跟踪到的调用次数；有范围过滤时包含没有命中的调用 |
| `hits` | integer，≥ 0 | 命中的调用总数 |
| `unique` | integer，≥ 0 | `hits` 数组的长度（默认是不同栈的数量，`--no-dedupe` 时是命中记录数） |
| `suppressed` | integer，≥ 0 | 被 `--max-hits` 截掉的栈数；C 过滤器按 C 侧 key 计 |

`hits[]`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `index` | integer，≥ 1 | 该项的编号，从 1 开始，按数组顺序递增 |
| `target` | string | 被调用的函数，`模块:限定名`；模块名为空时只有限定名 |
| `count` | integer，≥ 1 | 这个栈出现的次数；`--no-dedupe` 时每项都是 1 |
| `frames` | array of object | 从最外层到最内层，至少一项；最后一项是 `target` 对应的函数 |

`frames[]`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `file` | string | 显示路径：当前目录内是相对路径，标准库是 `<stdlib>/...`，其余保持代码对象里的文件名（可能是绝对路径或 `<...>`） |
| `path` | string | 绝对路径；文件名以 `<` 开头时原样保留 |
| `line` | integer，≥ 0 | 帧当前执行到的行号；模块体入口是 0 |
| `function` | string | 显示用函数名：方法是 `Class.method`，嵌套函数是短名，模块体是 `<module>` |
| `qualname` | string | 代码对象的 `co_qualname`；没有这个属性的版本用 `co_name` |
| `module` | string | 该帧的 `__name__`，可能为空字符串 |
| `source` | string 或 null | `-s` 时是源码行，最多 200 个字符，取不到时为 `null`；没有 `-s` 时始终为 `null` |

JSON 模式下 callwatch 自己不打印横幅和汇总，但被观察程序写到 stdout 的内容不会消失；需要干净的 JSON 时用 `-o` 写到文件，或者只观察不向 stdout 输出的入口。

## 选项

| 选项 | 作用 |
| --- | --- |
| `--allowed-dirs DIRS` | `:` 分隔的绝对目录；只记录定义在这些目录下的调用 |
| `--all` | 记录每一次调用，包括标准库和第三方库；不能与 `--allowed-dirs` 同用 |
| `-f, --format text\|oneline\|json` | 输出格式，默认 `text` |
| `-o, --output FILE` | 把 callwatch 的输出写到 FILE；默认为空，写到 stdout |
| `-s, --source` | 每个帧下面附一行源码 |
| `--no-dedupe` | 每次命中都打印，不合并相同的栈 |
| `--max-hits N` | 最多记录 N 个不同的栈，0 表示不限；C 过滤器按 C 侧 key 计，展示的栈可能更少 |
| `--max-user-code-stack-length N` | user-code 帧数超过 N 时整条不记录，-1 表示不限，默认 32 |
| `--keep-bootstrap` | 保留 runpy、importlib 的帧 |
| `--filter auto\|python\|c_portable\|c_native` | 选择过滤器，默认 `auto` |
| `-m, --module MODULE` | 按模块运行，等价于 `python -m MODULE` |
| `-q, --quiet` | 不打印横幅和汇总 |
| `--strict` | 没有任何命中时以状态码 3 退出 |
| `-h, --help` | 帮助 |
| `-V, --version` | 版本 |

退出码：脚本正常结束时为 0；脚本自己的 `sys.exit(n)` 原样传递；未捕获的异常打印脚本自己的 traceback 后以 1 退出；用法错误为 2；`--strict` 无命中为 3；Ctrl-C 为 130。

## 去重

默认按调用栈的 `(文件, 行号, 函数)` 序列去重，同一个栈再次出现只把次数加一，结束时按次数排序列出。

C 过滤器在 C 里按 64 位栈哈希去重，结束时会再按显示序列合并一次；命中次数在 C 表里累加，`--max-hits` 截掉的栈记在 `suppressed` 里。

`--max-hits` 在 C 过滤器下按 C 侧栈 key 计数；这些 key 里有一部分会在 Python 侧被过滤掉，所以最终展示的栈数可能少于 N，`suppressed` 也按 C 侧 key 计。

计算这个栈哈希时，每一帧先取一个值：user-code 帧取代码对象与字节码偏移的哈希，其他帧取 0；再按 `seed ^= hash_value(v) + 0x9e3779b9 + (seed << 6) + (seed >> 2)` 逐帧累计。注意 `hash_combine(seed, 0)` 不是恒等，所以非 user-code 帧的**数量和位置**仍会影响栈 key，被忽略的是它们的代码身份。`--all` 时所有帧都按 user-code 参与。python 过滤器用零槽位做同样的区分。

## 限制

只记录执行到的路径，没有跑到的分支不会出现；要覆盖更多路径，需要让 workload 走到它们。

C 代码触发的回调（`list.sort` 的 key、信号处理、扩展模块的回调）在栈里从最近的 Python 帧开始，看不到 C 调用者。

子进程不跟踪。父进程里安装的 profile 钩子不会被 `subprocess`、`multiprocessing` 继承；要观察子进程，对子进程的命令再运行一次 callwatch。

生成器与协程每次恢复都算一次调用，同一个 `yield` 位置可能因此产生多个栈。

装饰器包住函数时，watch 的是真正执行的函数体：包装函数会出现在栈里。若符号被替换成别的代码对象（例如包装器不调用原函数而直接返回），记录到的是包装器本身。

启动前已经安装的 profile 钩子（cProfile 一类）会被串联调用；脚本启动后再调用 `sys.setprofile` 会覆盖 callwatch。coverage 用的是 `sys.settrace`，与 callwatch 互不覆盖，但都变慢。

每次 Python 调用都要进一次 hook。`python` 过滤器在 200k 次调用的循环里，目录完全不命中时约 0.14s，直接运行约 0.04s；命中后每个新栈还要抓取栈帧。C 过滤器把每次调用的固定成本压到几十纳秒，代价是锁定了 CPython 版本（`c_native`）或者需要在目标解释器里编译扩展（`c_portable`）。

`c_native` 依赖内部头文件 `internal/pycore_frame.h`，没有安装 Python 开发头文件、或者版本还没适配时不可用；`c_portable` 只用公开 API，但 3.12 以下没有 `sys.monitoring`，会走 `PyEval_SetProfile`，开销高于 3.12。

C 过滤器对 64 位栈哈希不做碰撞校验；`--all` 记录全量时，极小概率两个不同栈会被合并。

## 文件

- [callwatch/cli.py](callwatch/cli.py)：参数解析、过滤器选择、脚本与模块的启动方式、退出码
- [callwatch/recorder.py](callwatch/recorder.py)：Python 钩子、栈抓取、去重、输出，以及 C 过滤器的接线
- [callwatch/matcher.py](callwatch/matcher.py)：记录范围判定（user-code / 目录）
- [callwatch-1.schema.json](callwatch-1.schema.json)：`-f json` 输出的 JSON Schema
- [callwatch/_callwatch.c](callwatch/_callwatch.c)：`c_native` / `c_portable` 两个 C 过滤器
- [setup.py](setup.py)：可选的 C 扩展构建
- [demo/app.py](demo/app.py)：带线程、循环、异常的示例入口
- [tests/test_callwatch.py](tests/test_callwatch.py)：57 个用例，覆盖输出格式、记录范围、去重、退出码、三种过滤器、JSON schema 与管道

## 测试

```
cd /Users/bytedance/workspace/callwatch
python3 -m unittest discover -s tests -v
```
