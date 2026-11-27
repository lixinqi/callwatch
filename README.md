# callwatch

启动一个 Python 程序，记录真正执行到的调用栈。不带 `--allowed-dirs` 时记录每一次 Python 调用（等同 `--all`）；带 `--allowed-dirs` 时只记录定义在这些目录下的函数调用。三个过滤器（python / c_portable / c_native）共用同一个回调，负责判断“这个栈见过没有”；回调只在新栈出现时构造并记录一次。

## 用法

在项目目录内：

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

不带 `--allowed-dirs` 时进入全量模式，记录每一次调用：

```
python3 -m callwatch demo/app.py
```

`--all` 仍然可以显式写出；下面这条同时指定过滤器：

```
python3 -m callwatch --all --filter=c_native demo/app.py
```

选项写在脚本名或 `-m` 之前；脚本名之后的参数原样传给脚本，不参与 callwatch 的解析。

## 过滤器（filter）

| filter | 机制 | 兼容性 | 全量 40 万次调用 |
| --- | --- | --- | --- |
| 裸跑（对照） | 不加 callwatch | — | 0.03–0.05s |
| `c_native` | `sys.monitoring` + 内部 `_PyInterpreterFrame`，无帧对象物化 | 目前只支持 CPython 3.12；每个小版本单独适配 | 0.05–0.07s |
| `c_portable` | `sys.monitoring`（3.12+）或 `PyEval_SetProfile`（更早版本），只用公开 C API | 有编译器即可在各版本构建 | 0.06–0.08s |
| `python` | 纯 Python `sys.setprofile` | 所有版本，无需构建 | 1.1–1.2s |

同一台机器、CPython 3.12、20 万次循环（约 40 万次调用）、进程级计时（含解释器启动）。

`auto` 的规则：带 `--allowed-dirs` 时用 `python`；全量模式（不带 `--allowed-dirs`，或显式 `--all`）时优先 `c_native`，不可用则 `c_portable`，再不行回退 `python`。C 过滤器只支持全量模式，因为目录匹配没有下沉到 C；带 `--allowed-dirs` 时固定用 `python` 过滤器。

三个过滤器只负责“这个栈是否第一次出现、出现几次”，新栈统一交给 `Recorder._on_new_stack`；`python` 过滤器把自己已经抓好的帧一起传过去，C 过滤器只传帧对象和 key。命中后的 `Hit` 构造、显示和汇总只有一份实现。

构建 C 扩展：

```
python3 -m pip install -e .
# 或者只编译到源码目录
python3 setup.py build_ext --inplace
```

扩展是 `optional=True`：没有编译器或构建失败时，`--filter=python` 仍然可用，`c_native` / `c_portable` 会在启动时报错。

C 过滤器在运行时缓冲所有新栈，结束时按显示出来的 `(文件, 行号, 函数)` 序列合并，再把次数写回；`python` 过滤器是边命中边打印的。`c_native` 和 `c_portable` 的 key 用的是代码对象地址和字节码偏移，不是源码行号，所以内部去重粒度和 `python` 过滤器不完全一样，但最终展示和计数一致。

## 输出

`demo/deco.py` 在 `demo` 目录下；`--allowed-dirs` 指向 `demo` 时，它记录到 4 个不同的栈：

```
callwatch: filter=python, watching calls under /Users/bytedance/workspace/callwatch/demo in demo/deco.py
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

callwatch: 4 unique stack(s), 4 hit(s), 17 traced call(s)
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
  "filter": "python",
  "allowed_dirs": [
    "/Users/bytedance/workspace/callwatch/demo"
  ],
  "stats": {
    "calls": 18,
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
| `allowed_dirs` | array of string | 生效的目录，绝对路径；全量模式为空数组 |
| `stats` | object | 计数，字段见 `stats` 表 |
| `hits` | array of object | 记录下来的栈：默认每个不同的栈一项，`--no-dedupe` 时每次命中一项；没有命中时为空数组 |

`stats`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `calls` | integer，≥ 0 | 跟踪到的调用次数；带 `--allowed-dirs` 时包含没有命中的调用 |
| `hits` | integer，≥ 0 | 命中的调用总数 |
| `unique` | integer，≥ 0 | `hits` 数组的长度（默认是不同栈的数量，`--no-dedupe` 时是命中记录数） |
| `suppressed` | integer，≥ 0 | 被 `--max-hits` 截掉、没有写进 `hits` 数组的记录数 |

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

JSON 模式下 callwatch 自己不打印横幅和汇总，但被观察程序写到 stdout 的内容不会消失；需要干净的 JSON 时，只观察不向 stdout 输出的入口。

## 目录限制

`--allowed-dirs` 是唯一的筛选方式：只记录代码对象定义在这些目录下的调用。值是一组绝对路径，用 `:` 分隔：

```
python3 -m callwatch --allowed-dirs=/repo/a:/repo/b script.py
```

匹配的是被调用函数所在文件的绝对路径，不是调用点的位置。目录边界按路径分隔符判断：`/repo/a` 匹配 `/repo/a/x.py`，不匹配 `/repo/ab/x.py`。路径会做 `realpath`，尾部斜杠和符号链接都会被解析。可以重复给 `--allowed-dirs`，取并集；每一项都必须是绝对路径。

不存在或拼错的目录不会单独报错，只是里面的函数不会命中；需要“必须有命中”时用 `--strict`。

没有 glob、`@FILE`、逗号分隔这些写法，也没有排除项。不带 `--allowed-dirs` 时记录每一次调用；`--all` 可以显式写出，但不能和 `--allowed-dirs` 同用。

## 选项

| 选项 | 作用 |
| --- | --- |
| `--allowed-dirs DIRS` | `:` 分隔的绝对目录；只记录定义在这些目录下的调用 |
| `--all` | 记录每一次调用；不带 `--allowed-dirs` 时这是默认行为，不能与 `--allowed-dirs` 同用 |
| `-f, --format text\|oneline\|json` | 输出格式，默认 `text` |
| `-d, --depth N` | 只保留最内层 N 个帧，0 表示全部 |
| `-s, --source` | 每个帧下面附一行源码 |
| `--no-dedupe` | 每次命中都打印，不合并相同的栈 |
| `--max-hits N` | 记录到 N 个不同的栈后不再新增，0 表示不限 |
| `--keep-bootstrap` | 保留 runpy、importlib 的帧 |
| `--filter auto\|python\|c_portable\|c_native` | 选择过滤器，默认 `auto` |
| `-m, --module MODULE` | 按模块运行，等价于 `python -m MODULE` |
| `-q, --quiet` | 不打印横幅和汇总 |
| `--strict` | 没有任何命中时以状态码 3 退出 |
| `-h, --help` | 帮助 |
| `-V, --version` | 版本 |

退出码：脚本正常结束时为 0；脚本自己的 `sys.exit(n)` 原样传递；未捕获的异常打印脚本自己的 traceback 后以 1 退出；用法错误为 2；`--strict` 无命中为 3；Ctrl-C 为 130。

## 去重

默认按调用栈的 `(文件, 行号, 函数)` 序列去重，同一个栈再次出现只把次数加一，结束时按次数排序列出。`-d` 截断发生在去重之前，所以截得越短，不同来源的栈越容易合并成一个（`-d 1` 时所有命中都只剩目标函数那一帧）。

C 过滤器在 C 里按 64 位栈哈希去重，结束时会再按显示序列合并一次；命中次数在 C 表里累加，`--max-hits` 截掉的栈记在 `suppressed` 里。

## 限制

只记录执行到的路径，没有跑到的分支不会出现；要覆盖更多路径，需要让 workload 走到它们。

C 代码触发的回调（`list.sort` 的 key、信号处理、扩展模块的回调）在栈里从最近的 Python 帧开始，看不到 C 调用者。

子进程不跟踪。父进程里安装的 profile 钩子不会被 `subprocess`、`multiprocessing` 继承；要观察子进程，对子进程的命令再运行一次 callwatch。

生成器与协程每次恢复都算一次调用，同一个 `yield` 位置可能因此产生多个栈。

装饰器包住函数时，watch 的是真正执行的函数体：包装函数会出现在栈里。若符号被替换成别的代码对象（例如包装器不调用原函数而直接返回），记录到的是包装器本身。

启动前已经安装的 profile 钩子（cProfile 一类）会被串联调用；脚本启动后再调用 `sys.setprofile` 会覆盖 callwatch。coverage 用的是 `sys.settrace`，与 callwatch 互不覆盖，但都变慢。

每次 Python 调用都要进一次 hook。`python` 过滤器在 200k 次调用的循环里，目录完全不命中时约 0.14s，直接运行约 0.04s；命中后每个新栈还要抓取栈帧。C 过滤器把每次调用的固定成本压到几十纳秒，代价是锁定了 CPython 版本（`c_native`）或者需要在目标解释器里编译扩展（`c_portable`）。

`c_native` 依赖内部头文件 `internal/pycore_frame.h`，没有安装 Python 开发头文件、或者版本还没适配时不可用；`c_portable` 只用公开 API，但 3.12 以下没有 `sys.monitoring`，会走 `PyEval_SetProfile`，开销高于 3.12。

C 过滤器对 64 位栈哈希不做碰撞校验；全量模式记录时，极小概率两个不同栈会被合并。

## 文件

- [callwatch/cli.py](callwatch/cli.py)：参数解析、过滤器选择、脚本与模块的启动方式、退出码
- [callwatch/recorder.py](callwatch/recorder.py)：Python 钩子、栈抓取、去重、输出，以及 C 过滤器的接线
- [callwatch/matcher.py](callwatch/matcher.py)：目录匹配
- [callwatch-1.schema.json](callwatch-1.schema.json)：`-f json` 输出的 JSON Schema
- [callwatch/_callwatch.c](callwatch/_callwatch.c)：`c_native` / `c_portable` 两个 C 过滤器
- [setup.py](setup.py)：可选的 C 扩展构建
- [demo/app.py](demo/app.py)：带线程、循环、异常的示例入口
- [tests/test_callwatch.py](tests/test_callwatch.py)：44 个用例，覆盖输出格式、目录限制、去重、退出码、三种过滤器、JSON schema 与管道

## 测试

```
cd /Users/bytedance/workspace/callwatch
python3 -m unittest discover -s tests -v
```
