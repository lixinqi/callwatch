# 比较两次运行

[转换函数](../convert_callwatch_results_to_set_of_func_names.py)将两份 `callwatch/1` 报告转换为 `StackInfo`，[距离函数](../get_stacks_diff_by_func_name.py)比较函数名栈及其累计命中次数。文件路径、行号和源码不参与比较，因此两次运行之间的代码移动不会直接造成差异。

## 数据类型

`StackInfo` 是包含以下两个字段的 Python dict：



| 字段                     | Python 类型                    | 内容                       |
| ---------------------- | ---------------------------- | ------------------------ |
| `stacks`               | `set[tuple[str, ...]]`       | 不同函数名栈的集合，最外层帧在前，命中函数在最后 |
| `stack2repeated_count` | `dict[tuple[str, ...], int]` | 每个函数名栈的累计命中次数            |

转换函数按 `hits[].frames[].function` 构造每个栈。同一函数名栈对应多条 `hit` 时，累加所有 `hit.count`，包括不同调用位置或不同线程的记录。两字段满足 `stacks == set(stack2repeated_count)`。`pid` 与 `tid` 只用于查看一次运行中栈的来源，不参与两次运行的函数名栈匹配；比较函数继续跨线程汇总次数。

已有栈的次数必须是正整数，布尔值不是合法次数。缺失或非法的计数、错误的报告格式和空帧链会被拒绝，计数不会默认为 1。

## 三类栈与距离公式

设第一次运行的函数名栈集合为 A，第二次运行的集合为 B，U 表示两者的并集。某侧没有栈 s 时，该侧次数记为零。

每条栈的距离贡献是次数相对差：



* s 是一条函数名栈，即按最外层到最内层排列的函数名元组。

* `c_a(s)` 是栈 s 在第一次运行中的累计命中次数，对应 `a["stack2repeated_count"].get(s, 0)`。

* `c_b(s)` 是同一栈 s 在第二次运行中的累计命中次数，对应 `b["stack2repeated_count"].get(s, 0)`。

累计命中次数是该报告中所有函数名栈等于 s 的 `hit.count` 之和，不是栈的帧数，也不是不同栈的数量。某次运行没有栈 s 时，对应次数为零。

$$
p(s)=\frac{|c_a(s)-c_b(s)|}{c_a(s)+c_b(s)}.
$$

由于 s 属于并集 U，至少一侧次数为正，分母不会为零。三类栈统一使用这个公式：



| 类别  | 条件            | 单条贡献      |
| --- | ------------- | --------- |
| 完全交 | 函数名栈一致，累计次数相同 | 0         |
| 部分交 | 函数名栈一致，累计次数不同 | 大于 0、小于 1 |
| 对称差 | 函数名栈只存在于一侧    | 1         |

两侧不同栈即使次数相同，也各属于对称差。同一栈次数变化只属于部分交，不计作两条对称差。

总距离取并集中各栈贡献的平均值：

$$
d(a,b)=
\begin{cases}
0,& U=\varnothing,\\
\displaystyle\frac{\sum_{s\in U}p(s)}{|U|},& U\ne\varnothing.
\end{cases}
$$

这等价于「对称差数量加上部分交贡献之和，再除以并集大小」。完全交贡献为零，但仍计入分母。每条函数名栈在平均值中占同等份额，次数相对差只决定该栈的贡献，不以总调用次数给不同栈加权。交换两次运行不会改变结果。

## 数值与端点含义



* 两侧只有同一条栈，次数从 10 变为 11：距离为 1/21，约 0.047619。

* 两侧只有同一条栈，次数从 10 变为 100：距离为 90/110，约 0.818182。

* 并集中有 1 条完全交、1 条部分交（10 次与 11 次）和 2 条对称差：距离为 (2+1/21)/4，约 0.511905。

* 距离为 0 表示两侧栈和累计次数完全一致；两个空输入也定义为 0。

* 距离为 1 表示两侧没有公共函数名栈，包含一侧为空、另一侧非空的情况。同一栈即使次数差距很大，也仍属于部分交，贡献小于 1。

## 生成报告与命令行比较

分别在对应代码版本下运行相同负载，用 `-f json -o FILE` 保存两份报告。`-o` 将报告和应用标准输出分开，避免应用输出破坏 JSON。以下命令用同一入口演示调用流程：



```
python -m callwatch -f json -o before.json examples/process_orders.py
python -m callwatch -f json -o after.json examples/process_orders.py
python -m get_stacks_diff_by_func_name before.json after.json
```

在仓库根目录运行比较命令，或将仓库根目录加入 `PYTHONPATH`。成功时只输出一个浮点数；参数错误、无效报告或文件读取失败时向 stderr 输出原因，以状态码 2 退出。

## Python 调用

转换函数接受解析后的 `callwatch/1` 报告对象、JSON 字符串、字符串文件路径或 `pathlib.Path`。距离函数接受两份 `StackInfo`：



```
from convert_callwatch_results_to_set_of_func_names import (
    convert_callwatch_results_to_set_of_func_names as convert,
)
from get_stacks_diff_by_func_name import get_stacks_diff_by_func_name

before = convert("before.json")
after = convert("after.json")
score = get_stacks_diff_by_func_name(before, after)
print(score)
```

用 `before["stacks"]` 查看函数名栈集合，用 `before["stack2repeated_count"]` 查看次数映射。

## 评估边界



* `function` 是显示用函数名：方法是 `Class.method`，嵌套函数是短名，模块体是 `<module>`。不同文件中的同名函数可能被合并为同一个函数名栈。

* 递归调用保留重复帧，`("f", "f")` 与 `("f",)` 是不同栈。

* 两次运行应固定输入、范围、过滤器、深度及数量上限，并检查报告的 `stats.suppressed`。截断、不同负载或不同后端的去重差异也可能改变距离。

* 文本报告不能直接传入转换函数。该指标只比较采集到的栈和次数，不证明业务结果等价。

## 附录：Viba 类型定义

以下定义对应当前 Python 实现。



```
Stack =
  tuple[str, ...] { 函数名序列，最外层在前 }

StackSet =
  set[Stack] { 不同函数名栈的集合 }

Stack2RepeatedCount =
  dict[Stack, int] { 每个栈的累计次数，正整数 }

StackInfo =
    Object                                     { 栈集合和次数映射 }
  * $stacks StackSet                           { 不同函数名栈 }
  * $stack2repeated_count Stack2RepeatedCount  { 键与 stacks 完全一致 }

FuncNameStacksDiff =
  float { 0 到 1，0 完全相同，1 无公共栈 }

convert_callwatch_results_to_set_of_func_names =
     StackInfo
  <- $result Any { 报告对象、JSON 文本或文件路径 }
  <- { 提取函数名栈，按同一栈累加命中次数 }

get_stacks_diff_by_func_name =
     FuncNameStacksDiff
  <- $a StackInfo { 第一次运行的栈和次数 }
  <- $b StackInfo { 第二次运行的栈和次数 }
  <- { 缺失次数记零，取并集内次数相对差的平均值 }
```

[返回文档目录](index.md)