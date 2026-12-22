# Callwatch 调用栈采集开销对照实验

[返回性能选型](../../docs/performance.md)

实验使用 Apple M5 Pro、macOS 26.6.2、CPython 3.12.14。单线程运行两种纯 Python 任务。一组循环调用 20 万次短函数，另一组分 50 批处理 10 万行日志，每批 4 组，每组 500 行。输入在计时前准备，逐轮核对返回值。默认只记录 `workloads` 目录下的调用。

## 版本对照

[版本对照脚本](version_comparison.py) 在独立进程中预热并运行 7 轮，表中为业务窗口耗时中位数。基线取 `3961798`。自动选择的过滤器均为 `c_native`。

| 采集方式 | 20 万次短调用 | 10 万行日志 |
| --- | ---: | ---: |
| 无采集 | 6.831 ms | 6.772 ms |
| 基线 C 去重 | 9.735 ms | 6.785 ms |
| 当前 C 去重 | 9.740 ms | 6.986 ms |
| 基线 Python 去重 | 439.960 ms | 19.099 ms |
| 当前 Python 去重 | 450.811 ms | 18.597 ms |

输出文件中 `hit` 和 `batch` 对应上表两种任务，`miss` 将目录设为不会命中的路径。`old-every` 和 `new-every` 仅在日志任务中运行，使用 Python 过滤器并关闭去重。

## 分阶段实验

[分阶段脚本](recording_costs.py) 在同一进程内随机排列各配置的顺序，预热后执行 9 轮。每轮核对栈数、命中次数和业务返回值。记录启动、业务运行、停止、导出和全程各阶段耗时，单位为毫秒。原始样本在 `samples_ms` 中，[结果汇总](../../docs/performance.md)按阶段分别取中位数。

## 复现

在含基线提交的仓库根目录使用 CPython 3.12，保持 Python 断言开启。以下命令将原始数据保存到临时目录。

```bash
python -m pip install 'setuptools>=68' wheel
python setup.py build_ext --inplace
results=$(mktemp -d)
python tests/performance/recording_costs.py > "$results/recording_costs.json"
base=$(mktemp -d)
git archive 3961798 | tar -xf - -C "$base"
(cd "$base" && python setup.py build_ext --inplace)
python tests/performance/version_comparison.py --baseline "$base" > "$results/version_comparison.json"
echo "$results"
```

## 按函数采集输入输出

[stack_io.py](stack_io.py) 预热一轮，再随机排列无采集、默认栈和开启 `--io` 三种配置。每轮检查业务结果、栈数、各栈命中次数、样本数、引用目标和 Tensor 输出形状。输出保留业务耗时 `work_ms` 和全程耗时 `total_ms` 的原始样本与中位数，以及 JSON 字节数 `bytes`、样本数 `samples` 和引用数 `references`。

以下命令使用前面的 `results` 目录。`--per-stack` 指向按栈采样的参考代码，用于在独立进程中复测旧版本。`--baseline` 指向只记录栈的版本。两项均为实验脚本选项。需要测试 PyTorch CPU 负载时先安装 PyTorch。去掉 `--torch` 可运行纯 Python 负载。

```bash
reference=$(mktemp -d)
git archive 3b28c54 | tar -xf - -C "$reference"
(cd "$reference" && python setup.py build_ext --inplace)
prior=$(mktemp -d)
git archive f694dd2 | tar -xf - -C "$prior"
(cd "$prior" && python setup.py build_ext --inplace)
python tests/performance/stack_io.py --baseline "$reference" --torch --rounds 15 > "$results/stack-only.json"
python tests/performance/stack_io.py --per-stack "$prior" --torch --rounds 15 > "$results/per-stack.json"
python tests/performance/stack_io.py --torch --rounds 15 > "$results/per-function.json"
python tests/performance/stack_io.py --filter c_portable --torch --rounds 11 > "$results/portable.json"
python tests/performance/stack_io.py --filter python --torch --rounds 11 > "$results/python.json"
```

- `identity` 和 `relu` 的输入形状为 `[16, 4096]`，矩阵乘法 `project` 使用 `[64, 512]` 和 `[512, 512]`。均为单线程 CPU、float32。纯 Python 过滤器下，重复调用次数缩小至十分之一。
- `new_sites` 在 1,000 个源码行调用同一函数，`new_functions` 在 1,000 个源码行分别调用 1,000 个函数。含外层函数在内，两组各有 1,001 条栈，预期分别保留 2 份和 1,001 份元信息。生成函数和编译代码在计时前完成。

[查看耗时和开销对照](../../docs/performance.md)
