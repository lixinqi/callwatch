# 用调用栈定位执行路径

## 谁调用了这个函数

以[订单示例](../examples/process_orders.py)为例，下面的命令只记录示例目录里的函数，同时保存调用处的源码。

```bash
python -m callwatch --allowed-dirs="$PWD/examples" --source --no-dedupe --strict -f json -o directory.json examples/process_orders.py
```

在 `directory.json` 的 `hits` 中找到 `target` 为 `__main__:subtotal` 的栈。由内向外读最后三帧，就能定位调用位置。

| 帧 | 函数 | 对应源码 |
| --- | --- | --- |
| `frames[-1]` | `subtotal` | `def subtotal(prices):` |
| `frames[-2]` | `validate_order` | `return subtotal(prices)` |
| `frames[-3]` | `checkout` | `amount = validate_order(prices)` |

目录范围决定哪些调用触发采栈。即使外层调用者定义在目录之外，它也可能出现在帧链中。

## 同一路径执行了多少次

默认配置将重复命中累计到 `count` 中。一个函数可以从多个位置被调用，要查看函数的总命中次数，需要把所有相同 `target` 的 `count` 加起来。上面的命令指定了 `--no-dedupe`，每次命中都会单独保留，每条记录的 `count` 都是 1。

## 查看函数第一次收到和返回的数据类型

```bash
python -m callwatch --io -f json -o io.json examples/process_orders.py
```

打开 `io.json`，找到 `__main__:subtotal`。本次调用的 `io.inputs.prices` 是长度为 3 的列表，`io.output.type` 为 `int`。参数和返回值的具体数值不会写入报告。

同一函数可以从不同位置进入。每条栈照常单独计数，所有路径共享该函数的首份样本。下面的命令可以查看多条路径如何调用 `util:helper`。

```bash
python -m callwatch --io --allowed-dirs="$PWD/demo" -f json -o shared.json demo/app.py
```

第一条命中包含 `io`。后续记录的 `io_ref` 指向它的 `index`。例如 `io_ref` 为 9 时，可以读取 `report["hits"][8]["io"]`。这个样本只反映首次调用，其他路径传入的 Tensor 形状可能不同。需要分别观察预热和正式请求时，请为两个阶段各创建一个 [Recorder](python-api.md)。

## 对照两次运行

1. 固定输入、预热方式、采集范围、过滤器、深度和记录上限。用 `-o` 分别保存报告。
2. 先检查 `stats.suppressed`。如果有记录被截断，缩小范围或增大 `--max-hits`。超过深度上限的路径也会被跳过。
3. 按目标函数、相对路径和调用位置比较帧链与次数。跨版本比较时要考虑行号移动，栈编号只在当前报告内有效。

[返回文档目录](index.md)
