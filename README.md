# Callwatch

记录 Python 程序实际执行的调用栈，查看谁在什么位置调用了某个函数，以及同一路径执行了多少次。支持 Python 3.9 及以上版本，无第三方运行时依赖。

## 快速体验

在仓库根目录、已激活的虚拟环境中运行以下命令。

```bash
python -m pip install -e .
python -m callwatch -f json -o stacks.json examples/process_orders.py
```

[订单示例](examples/process_orders.py) 打印结算结果 `30`。打开 `stacks.json`，在 `hits` 中找到 `__main__:subtotal`。它的 `frames` 末尾依次是 `checkout → validate_order → subtotal`，其中 `validate_order` 帧的行号指向调用 `subtotal` 的位置。

## 采集选项

| 想查看的内容 | 默认行为 | 可选配置 |
| --- | --- | --- |
| 哪些函数被调用 | 用户代码 | `--allowed-dirs` 指定目录，`--all` 包含依赖库 |
| 调用位置 | 文件、行号、函数名和帧链 | `--source` 附上源码 |
| 重复调用 | 合并相同栈并计数 | `--no-dedupe` 逐次保留 |
| 记录规模 | 最多 32 个用户代码帧，栈数不限 | `--max-user-code-stack-length` 和 `--max-hits` |
| 报告格式 | 多行文本 | `-f oneline` 或 `-f json`，用 `-o` 单独写入文件 |

## 比较两次运行

两次运行之间代码可能变动，因此按栈中每一帧的函数名比较，忽略文件路径、行号和命中次数。分别保存两次运行的 JSON 报告后，可以直接计算 0 到 1 之间的 Jaccard 距离：

```bash
python -m callwatch -f json -o before.json examples/process_orders.py
python -m callwatch -f json -o after.json examples/process_orders.py
python -m get_stacks_diff_by_func_name before.json after.json
```

也可以在 Python 中调用两个函数，先转换报告再比较：

```python
from convert_callwatch_results_to_set_of_func_names import (
    convert_callwatch_results_to_set_of_func_names,
)
from get_stacks_diff_by_func_name import get_stacks_diff_by_func_name

before = convert_callwatch_results_to_set_of_func_names("before.json")
after = convert_callwatch_results_to_set_of_func_names("after.json")
print(get_stacks_diff_by_func_name(before, after))
```

两份报告的函数名栈集合相同时距离为 0。输入要求、公式和边界见[比较两次运行](docs/compare-runs.md)。

## 文档

- [快速入门](docs/quickstart.md) · [使用指南](docs/user-guide.md) · [全部文档](docs/index.md)
- [命令行](docs/cli-reference.md) · [Python API](docs/python-api.md) · [比较两次运行](docs/compare-runs.md) · [迁移指南](docs/migration.md)
- [架构与采集原理](docs/architecture.md) · [报告格式](docs/report-format.md) · [性能实测](docs/performance.md)
- [版本变更](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)

## 源码导航

[命令行](callwatch/cli.py) · [栈记录器](callwatch/recorder.py) · [范围匹配](callwatch/matcher.py) · [原生过滤器](callwatch/_callwatch.c) · [自动化测试](tests/)
