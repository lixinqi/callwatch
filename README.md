# Callwatch

记录 Python 程序实际执行的调用栈、调用位置和命中次数。需要逐次分析时，可以独立增加函数调用流、主机耗时和参数摘要。支持 Python 3.9 及以上版本，无第三方运行时依赖。

## 快速体验

在仓库根目录、已激活的虚拟环境中安装当前版本。

```bash
python -m pip install -e .
```

[订单示例](examples/process_orders.py) 会打印结算结果 `30`。运行下面两条命令，分别生成基础报告和带调用流的报告。

```bash
python -m callwatch -f json -o stacks.json examples/process_orders.py
python -m callwatch --flow --strict -o flow.json examples/process_orders.py
```

在 `flow.json` 中，`stacks` 保留完整调用路径，`events` 依次列出三个标记函数。可以看到 `subtotal` 和 `apply_discount` 同属 `checkout`，也能从基础栈中找到未标记的中间函数 `validate_order`。

## 采集能力

每列表示单独启用该配置。✅ 表示提供，— 表示不额外采集。三个开关可以任意组合。

| 采集能力 | 原版调用栈 | 当前默认 | `--flow` | `--duration` | `--metadata` |
|---|:---:|:---:|:---:|:---:|:---:|
| 函数标识、文件和调用位置 | ✅ | ✅ | ✅ | ✅ | ✅ |
| 完整调用帧链（含未标记的中间函数） | ✅ | ✅ | ✅ | ✅ | ✅ |
| 调用栈去重与命中计数（次） | ✅ | ✅ | ✅ | ✅ | ✅ |
| 逐次采栈、源码、范围与深度选项 | ✅ | ✅ | ✅ | ✅ | ✅ |
| 函数进入或恢复的顺序 | — | — | ✅ | — | — |
| 同线程事件的父子关系 | — | — | ✅ | — | — |
| 开始、结束与总耗时（ns） | — | — | — | ✅ | — |
| 函数自身耗时（ns） | — | — | — | ✅ | — |
| 参数与返回类型、容器长度（项）、可用的调用行号与任务 ID | — | — | — | — | ✅ |

## 文档

- [快速入门](docs/quickstart.md) · [使用指南](docs/user-guide.md) · [全部文档](docs/index.md)
- [命令行](docs/cli-reference.md) · [Python API](docs/python-api.md) · [插件开发](docs/plugins.md)
- [架构与采集原理](docs/architecture.md) · [报告格式](docs/report-format.md) · [性能实测](docs/performance.md)
- [版本变更](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)

## 源码导航

[命令行](callwatch/cli.py) · [基础栈](callwatch/recorder.py) · [范围匹配](callwatch/matcher.py) · [事件窗口与插件](callwatch/events.py) · [Trace 导出](callwatch/trace.py) · [栈过滤器](callwatch/_callwatch.c) · [事件缓冲区](callwatch/_event_buffer.c) · [自动化测试](tests/)

使用与代码相同的 Git 提交或发布标签查看文档。开发分支的改动列在变更记录的 Unreleased 部分。
