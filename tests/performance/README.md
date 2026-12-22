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
