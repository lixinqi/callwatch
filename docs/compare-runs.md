# 比较两次运行

[convert_callwatch_results_to_set_of_func_names.py](../convert_callwatch_results_to_set_of_func_names.py) 和 [get_stacks_diff_by_func_name.py](../get_stacks_diff_by_func_name.py) 根据两份 `callwatch/1` JSON 报告计算函数名栈集合的差异。两次运行之间代码可能变动，栈只按帧的函数名比较，不使用文件路径、行号或命中次数。

## 输入要求

两份报告都通过 `-f json -o FILE` 生成。`-o` 将被观察程序的输出与报告分开，避免程序写到 stdout 的内容破坏 JSON。

```bash
python -m callwatch -f json -o before.json examples/process_orders.py
python -m callwatch -f json -o after.json examples/process_orders.py
```

上述命令用同一入口演示流程。实际比较时，在与两次代码版本对应的环境中运行相同负载，分别得到两份报告。

`convert_callwatch_results_to_set_of_func_names(result)` 接受三种形式：解析后的报告对象、JSON 字符串或 JSON 文件路径。返回值为 `set[tuple[str, ...]]`，其中每个元组按报告 `hits[].frames[]` 的顺序保存该栈每一帧的 `function` 字段，最外层在前，命中函数在最后。重复的栈在集合中只保留一份，`count`、`line`、`path` 和 `source` 不参与比较。

## 差异指标

`get_stacks_diff_by_func_name(a, b)` 返回两个集合的 Jaccard 距离：

\[
\frac{|a \triangle b|}{|a \cup b|}
\]

结果在 0 到 1 之间。两份报告的函数名栈集合完全相同时为 0；两个非空集合没有公共栈时为 1；两个集合都为空时定义为 0。对称差由只出现在 `a` 中的栈和只出现在 `b` 中的栈组成，因此函数调用链增删、改名或层级变化都会使该值上升。

## Python 调用

```python
from convert_callwatch_results_to_set_of_func_names import (
    convert_callwatch_results_to_set_of_func_names,
)
from get_stacks_diff_by_func_name import get_stacks_diff_by_func_name

before = convert_callwatch_results_to_set_of_func_names("before.json")
after = convert_callwatch_results_to_set_of_func_names("after.json")
score = get_stacks_diff_by_func_name(before, after)
print(score)
```

只想查看转换后的栈时，直接打印 `before`；每个元组是一组函数名调用链。

## 命令行调用

在仓库根目录或已将仓库根目录加入 `PYTHONPATH` 时，可以直接传入两份报告路径：

```bash
python -m get_stacks_diff_by_func_name before.json after.json
```

程序只输出一个浮点数。参数个数不为 2 时以状态码 2 退出。

## 解释结果时的边界

- `function` 是显示用函数名：方法是 `Class.method`，嵌套函数是短名，模块体是 `<module>`。不同文件中同名函数会被视为同一帧，修改函数名会体现为差异。
- 递归调用按栈中的重复帧数区分，`f -> f` 与 `f` 是两个不同的栈。
- 仅命中次数变化、未改变栈形状时，结果为 0；需要比较次数时，应另行读取 `hits[].count`。
- 报告文本输出不是 JSON，不能直接传入转换函数。

[返回文档目录](index.md)
