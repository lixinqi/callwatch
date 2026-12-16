# 快速入门

从包含此文档的源码版本开始，在仓库根目录运行。以下环境命令适用于 macOS 和 Linux。建议使用 CPython 3.12 验证可选 C 扩展。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

没有编译器时可使用 Python 后端。只运行命令行也可以在源码根目录直接用 `python -m callwatch`。从其他目录运行脚本或使用独立 Python 示例时，先安装包。

## 1. 找出执行路径

```bash
python -m callwatch -f json -o stacks.json examples/process_orders.py
```

程序打印 `30`，报告写入 `stacks.json`。在 `hits` 中找到目标为 `__main__:subtotal` 的记录，检查 `frames` 末尾的 `checkout → validate_order → subtotal`。同一路径的重复命中累加在 `count` 中。

## 2. 同时观察顺序与时间

```bash
python -m callwatch --flow --duration --strict -o events.json examples/process_orders.py
python -m callwatch.trace events.json events.trace.json
```

在 `events.json` 中检查 `features` 是否包含 `flow`、`duration`，`stats.events` 应为 3 个执行段，`stats.errors` 为空。用 Perfetto 打开 `events.trace.json` 查看时间轴。生成 Trace 需要开启 `--duration`。

## 3. 换成自己的入口

将脚本路径替换为程序入口，采集选项写在脚本或 `-m` 之前。首次观察大型应用时优先用绝对目录或提前登记标记函数，避免把依赖初始化全部记录为事件。详见[范围与组合](user-guide.md)。

[返回文档目录](index.md)
