# Callwatch 采集开销对照实验

[返回性能选型](../../docs/performance.md)

Apple M5 Pro、macOS 26.6.2、CPython 3.12.14。单线程运行两种纯 Python 任务。一组循环调用 20 万次短函数，另一组分 50 批处理 10 万行日志，每批 4 组，每组 500 行。输入在计时前准备。各组独立预热，逐轮核对返回值。表中为各阶段中位数，请使用同组基线。

## 相同功能的前后对照

[版本对照脚本](version_comparison.py) 在独立进程中运行 7 轮，仅计业务窗口，统一限定 `tests/performance/workloads` 目录。原版取 `16c99ac`。这里比较相同的基础栈去重功能，未开启事件。

| 采集方式 | 20 万次短调用耗时 | 10 万行日志处理耗时 |
| --- | ---: | ---: |
| 无采集 | 6.890 ms | 7.032 ms |
| 原版 C 去重 | 9.913 ms | 6.941 ms |
| 当前 C 去重 | 9.917 ms | 6.982 ms |
| 原版 Python 去重 | 456.981 ms | 19.820 ms |
| 当前 Python 去重 | 503.191 ms | 19.635 ms |

## 三项扩展的全部组合

[开关组合脚本](collection_options.py) 在同一进程随机排序测试 7 轮，仅计业务运行。固定同一目录，逐轮核对完整帧链、调用位置、次数和返回值。每种采集配置均命中 2 条路径，summarize 50 次、count_errors 200 次，所有扩展组合均产生 250 个执行段。

| 采集配置 | 日志业务耗时 | 相对无采集 | 基础调用栈 | 额外事件 |
| --- | ---: | ---: | ---: | ---: |
| 无采集 | 6.793 ms | 0.00%（基线） | 0 条调用栈 | 0 个执行段 |
| 仅基础栈 | 6.842 ms | +0.72% | 2 条调用栈 | 0 个执行段 |
| `--flow` | 6.869 ms | +1.11% | 2 条调用栈 | 250 个执行段 |
| `--duration` | 6.878 ms | +1.25% | 2 条调用栈 | 250 个执行段 |
| `--metadata` | 7.779 ms | +14.51% | 2 条调用栈 | 250 个执行段 |
| `--flow --duration` | 6.899 ms | +1.57% | 2 条调用栈 | 250 个执行段 |
| `--flow --metadata` | 7.815 ms | +15.04% | 2 条调用栈 | 250 个执行段 |
| `--duration --metadata` | 7.804 ms | +14.88% | 2 条调用栈 | 250 个执行段 |
| 三项全开 | 7.830 ms | +15.27% | 2 条调用栈 | 250 个执行段 |

## 运行、整理与导出成本

[分阶段脚本](recording_costs.py) 在同一进程随机排序测试 9 轮。全程含启动采集、业务运行、停止整理、汇总和临时文件写入，排除构造采集器、关闭文件与 fsync。标记只限制事件，基础栈仍覆盖用户代码。目录和全量配置同时改变两类记录的范围。

| 配置 | 短调用运行 | 短调用全程 | 日志运行 | 日志全程 | 日志基础栈 | 日志事件 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 无采集 | 7.062 ms | 7.062 ms | 6.972 ms | 6.972 ms | 0 条调用栈 | 0 个执行段 |
| 仅基础栈 C | 10.158 ms | 10.332 ms | 6.916 ms | 7.040 ms | 2 条调用栈 | 0 个执行段 |
| 全量计时 C | 14.613 ms | 233.359 ms | 6.948 ms | 7.416 ms | 4 条调用栈 | 251 个执行段 |
| 目录计时 C | 14.875 ms | 249.484 ms | 6.914 ms | 7.302 ms | 2 条调用栈 | 250 个执行段 |
| 标记计时 Python | 646.043 ms | 862.344 ms | 19.774 ms | 20.279 ms | 3 条调用栈 | 250 个执行段 |
| 标记计时 C | 14.425 ms | 234.388 ms | 7.030 ms | 7.502 ms | 3 条调用栈 | 250 个执行段 |
| 标记调用流 C | 13.182 ms | 178.941 ms | 6.967 ms | 7.359 ms | 3 条调用栈 | 250 个执行段 |

## 复现

在含基线提交的仓库根目录使用支持两种 C 扩展的 CPython 3.12 环境，保持 Python 断言开启。脚本将原始数据写到标准输出，以下命令用临时目录保存本次读数。仓库只维护可复现脚本和汇总。

```bash
python -m pip install 'setuptools>=68' wheel
python setup.py build_ext --inplace
results=$(mktemp -d)
python tests/performance/collection_options.py > "$results/collection_options.json"
python tests/performance/recording_costs.py > "$results/recording_costs.json"
base=$(mktemp -d)
git archive 16c99ac | tar -xf - -C "$base"
(cd "$base" && python setup.py build_ext --inplace)
python tests/performance/version_comparison.py --baseline "$base" > "$results/version_comparison.json"
echo "$results"
```
