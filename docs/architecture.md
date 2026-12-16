# 技术架构

一次采集包含一份完整的基础栈报告。选用扩展后，Callwatch 另行记录逐次执行段。下面的 Mermaid 图源与本页同文件维护，可以直接编辑和评审。

```mermaid
flowchart TB
    CLI["命令行 / Python API"] --> Scope["确定采集范围和额度"]
    Scope --> Stack["Recorder · 基础栈"]
    Scope -->|选择扩展| Events["EventRecorder · 执行段"]
    Stack --> Filter["范围过滤与栈去重"]
    Filter --> Hits["帧链 · 调用位置 · 命中次数"]
    Events --> Hooks["解释器回调 · 线程内嵌套栈"]
    Hooks --> Buffer["EventBuffer · C 或 Python"]
    Buffer --> Flow["--flow · 进入顺序与父事件"]
    Buffer --> Time["--duration · 主机计时"]
    Hooks --> Plugin["Plugin · 项目自定义字段"]
    Plugin --> Rows
    Hooks --> Fields["--metadata · 参数摘要"]
    Hits --> Base["callwatch/1"]
    Flow --> Rows["events · summary · stats"]
    Time --> Rows
    Fields --> Rows
    Base -->|仅基础栈| Output["基础报告"]
    Base -->|stacks| Report["扩展 JSON"]
    Rows --> Report
    Report -->|含计时| Trace["Chrome Trace / Perfetto"]
```

## 1. 入口与范围

[命令行](../callwatch/cli.py) 根据开关创建 [Recorder](../callwatch/recorder.py) 或 [EventRecorder](../callwatch/events.py)。后者持有独立的基础栈记录器。自动范围下基础栈沿用用户代码策略，标记仅筛选额外事件。显式目录和全量选项同时约束两者。[范围匹配器](../callwatch/matcher.py) 根据函数定义文件判断归属。

## 2. 基础栈如何去重

默认按调用栈的 `(文件, 行号, 函数)` 序列去重，同一个栈再次出现只把次数加一，结束时按次数排序列出。

C 过滤器在 C 里按 64 位栈哈希去重，结束时会再按显示序列合并一次。命中次数在 C 表里累加，`--max-hits` 截掉的栈记在 `suppressed` 里。

`--max-hits` 在 C 过滤器下按 C 侧栈 key 计数。这些 key 里有一部分会在 Python 侧被过滤掉，所以最终展示的栈数可能少于 N，`suppressed` 也按 C 侧 key 计。

计算这个栈哈希时，每一帧先取一个值，user-code 帧取代码对象与字节码偏移的哈希，其他帧取 0。再按 `seed ^= hash_value(v) + 0x9e3779b9 + (seed << 6) + (seed >> 2)` 逐帧累计。注意 `hash_combine(seed, 0)` 不是恒等，所以非 user-code 帧的**数量和位置**仍会影响栈 key，被忽略的是它们的代码身份。`--all` 时所有帧都按 user-code 参与。python 过滤器用零槽位做同样的区分。

[原生过滤器](../callwatch/_callwatch.c) 为代码对象缓存范围判断，并在停止时合并展示帧相同的记录。Python 过滤器逐次处理，同一行不同字节码偏移可能影响内部键及配额。基础栈过滤器自动选择顺序为 `c_native`、`c_portable`、`python`，实际后端看报告的 `filter`。

## 3. 逐次事件如何采集

CPython 3.12 及以上优先使用 `sys.monitoring`。全量和目录使用全局回调，标记函数使用局部回调，异常展开和生成器抛入另行筛选。指定 `CALLWATCH_PROFILE=1`、缺少监听槽位或版本较低时使用 `profile`，在一个回调中同时处理基础栈与事件。

采集窗口用组合方式持有独立的基础栈记录器。停止时先解除回调，再解码事件并关闭插件上下文。即使插件退出抛错，已完成的事件也可以通过 `as_dict()` 读取。

[原生事件缓冲区](../callwatch/_event_buffer.c) 按进入顺序分配事件 ID。原生缓冲区按线程状态 ID 分桶，空闲槽位可复用。额外的冲突节点在调用栈清空后释放。代码对象过滤结果使用四路组相联缓存。每个线程维护当前事件和嵌套深度。进入、恢复时保存父事件 ID，返回、挂起或异常退出时恢复父事件。每个执行段独立计数，只有启用计时才在边界读时钟。支持 GIL 的 POSIX CPython 3.12 及以上可构建该扩展，构建失败或显式关闭原生后端时使用 Python 缓冲区。

启用参数摘要或插件后，附加字段通过当前事件 ID 与执行段关联。基础栈与事件分别维护配额，停止后才将缓冲记录转换为逐条事件，计算自身耗时并汇总。

## 4. 消费报告

[报告格式](report-format.md) 说明如何判断可用字段。完整帧链用于对比调用位置与路径，逐次事件用于对齐嵌套和顺序，计时报告还可通过 [Trace 导出器](../callwatch/trace.py) 查看。详见[能力边界](limitations.md)。

[返回文档目录](index.md)
