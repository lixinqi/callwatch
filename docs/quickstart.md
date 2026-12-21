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

## 2. 查看调用位置

```bash
python -m callwatch --allowed-dirs="$PWD/demo" --source demo/deco.py
```

在 `decorated` 的栈中可以看到调用它的包装函数 `wrapper`。行号下方会显示对应的源码。

## 3. 换成自己的入口

将脚本路径替换为程序入口，采集选项写在脚本或 `-m` 之前。首次观察大型应用时，可用 `--allowed-dirs` 限定函数所在目录。详见[使用指南](user-guide.md)。

[返回文档目录](index.md)
