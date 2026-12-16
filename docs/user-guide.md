# 根据问题选择采集方式

## 先确定需要的证据

看一条路径是否执行、执行几次，先用基础栈。要区分同一路径的每次执行，按需追加事件字段。完整对比见[能力矩阵](../README.md)。

| 需要的信息 | 独立开关 | 该项负责的事件字段 |
|---|---|---|
| 函数调用流（进入顺序与父子关系） | `--flow` | `ordinal`、`parent_id` |
| 主机耗时 | `--duration` | `start_ns`、`end_ns`、`duration_ns`、`self_ns` |
| 通用参数类型 | `--metadata` | `inputs`、`output`、可用的 `caller_line` 和 `task_id` |

## 用同一笔订单对照三个维度

[示例代码](../examples/process_orders.py) 给 `checkout`、`subtotal` 和 `apply_discount` 加了 `@watch`，中间的 `validate_order` 保持原样。

```bash
python -m callwatch --flow -o flow.json examples/process_orders.py
python -m callwatch --duration -o times.json examples/process_orders.py
python -m callwatch --metadata -o types.json examples/process_orders.py
python -m callwatch --flow --duration --metadata -o combined.json examples/process_orders.py
```

| 进入序号 | 函数 | 已记录的父事件 | 基础栈中直接调用它的函数 |
| ---: | --- | --- | --- |
| 第 1 个 | `checkout` | 无 | 模块入口 |
| 第 2 个 | `subtotal` | `checkout` | `validate_order` |
| 第 3 个 | `apply_discount` | `checkout` | `checkout` |

**调用流**　按 `ordinal` 排列进入或恢复的顺序，用 `parent_id` 关联同一线程最近的已记录父事件。示例中第二、三个事件为兄弟节点，先后进入不代表二者嵌套。单开 `--flow` 不读每次调用的时钟，也不记录独立退出序号。

**主机耗时**　按 `summary` 中的累计 `self_ns` 排序，再用 `calls` 区分调用次数增加和单次执行变慢。订单检查没有独立事件，因此它在子事件之外消耗的时间仍记在 `checkout` 的自身耗时中。需要拆分这部分时，把 `validate_order` 也标记上。

**参数摘要**　查看 `subtotal` 的 `inputs.prices`，可以读出列表类型和长度 3 项。输出只保留类型摘要。对照两次运行时，用业务断言单独核实结果。

## 控制采集范围

没有标记时监控全部 Python 函数，包括标准库和第三方依赖。默认排除 Callwatch 自身和导入引导帧。首次执行 `@watch` 或 `watch(fn)` 后，仅保留登记后的标记函数，清除之前的临时事件并重置计数和上限。建议在程序入口先完成登记，再启动任务。只标记但没有实际调用时 `events` 为空，基础 `stacks` 仍保留其他命中的路径。标记既不清空既有基础栈，也不移除未标记的中间函数。显式 `--all` 和 `--allowed-dirs` 优先于自动范围，二者互斥。全量模式可能产生大量事件，特别是导入大型依赖时。

在标记模式下，基础栈仍默认采集用户代码。显式指定范围时，基础栈与扩展事件都使用该范围。

```bash
python -m callwatch --flow --allowed-dirs="$PWD/examples" -o directory.json examples/process_orders.py
python -m callwatch --all --duration --max-hits 2000 -o limited.json examples/process_orders.py
```

前者会额外看到 `validate_order`。后者最多保留 2,000 个额外事件，基础栈另有相同额度。检查 `stats.suppressed` 与 `stacks.stats.suppressed` 后再比较。

## 对照两次运行

1. 固定输入、预热、采集范围、过滤器、深度和配额。分别保存无采集的运行结果和耗时。
2. 看 [报告自检](report-format.md) 中的截断、异常与未完成事件。结果不完整时先缩短采集窗口。
3. 按函数、相对路径和调用上下文对齐基础栈，比较缺失路径、新增路径与命中次数。换版本后要考虑代码行号移动。
4. 用调用流检查顺序和父子关系。事件 ID 只在当前报告内有效。需要解释耗时差异时，两端再加相同的计时选项。
5. 关闭采集复测端到端耗时。结合[性能对照](performance.md)判断探针和导出的影响。

[返回文档目录](index.md)
