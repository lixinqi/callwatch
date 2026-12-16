# Callwatch 采集开销对照实验

[返回性能选型](../../docs/performance.md)

下表保留目录调整前的实测值，原始样本随对应脚本归档在 `results/`。基线为 `16c99ac`，扩展版读数可在 `8fcd6c9` 查到。复测时请将新结果写到单独文件。

Apple M5 Pro、macOS 26.6.2、CPython 3.12.14。单线程运行两种纯 Python 任务，一组循环调用 20 万次短函数 leaf，另一组分 50 批处理 10 万行日志，每批 4 组，每组 500 行，输入在计时前准备。逐轮对照未采集的返回值。各组独立预热，表中为中位数，请使用同组基线。

## 相同功能的前后对照

基线提交为 16c99ac。各配置在独立进程运行 7 轮，仅计业务运行，统一限定 tests/performance/workloads 目录。两版的 C 去重耗时接近，小幅差异不能证明加速。

| 采集方式 | 20 万次短调用耗时 | 10 万行日志处理耗时 |
| --- | ---: | ---: |
| 无采集 | 6.885 ms | 7.099 ms |
| 原版 C 去重 | 9.992 ms | 7.079 ms |
| 扩展版 C 去重 | 9.827 ms | 6.742 ms |
| 原版 Python 去重 | 436.180 ms | 17.680 ms |
| 扩展版 Python 去重 | 437.676 ms | 18.019 ms |

[复现脚本](version_comparison.py) · [逐轮样本](results/version_comparison.json)

## 三项扩展的全部组合

同进程随机顺序测 7 轮，仅计业务运行。8 种配置包括仅基础栈和 7 种扩展组合，另设无采集组。固定同一目录，逐轮核对完整帧链、调用位置、次数和返回值。每种配置都命中 2 条路径，summarize 50 次、count_errors 200 次，所有扩展组合均产生 250 个执行段。

| 采集配置 | 业务运行耗时 | 相对无采集 | 基础调用栈 | 额外事件 |
| --- | ---: | ---: | ---: | ---: |
| 无采集 | 6.654 ms | 0.00%（基线） | 0 条调用栈 | 0 个执行段 |
| 仅基础栈 | 6.662 ms | +0.13% | 2 条调用栈 | 0 个执行段 |
| --flow | 6.665 ms | +0.17% | 2 条调用栈 | 250 个执行段 |
| --watched | 6.677 ms | +0.35% | 2 条调用栈 | 250 个执行段 |
| --metadata | 7.481 ms | +12.43% | 2 条调用栈 | 250 个执行段 |
| --flow --watched | 6.672 ms | +0.27% | 2 条调用栈 | 250 个执行段 |
| --flow --metadata | 7.498 ms | +12.70% | 2 条调用栈 | 250 个执行段 |
| --watched --metadata | 7.485 ms | +12.49% | 2 条调用栈 | 250 个执行段 |
| 三项全开 | 7.546 ms | +13.42% | 2 条调用栈 | 250 个执行段 |

日志处理时，单开计时相对无采集增加 0.35%，单开参数摘要增加 12.43%，三项全开增加 13.42%。参数摘要需要访问形参并遍历容器。三项共享事件记录，组合开销应实测。微小差异可能受运行波动影响。

[复现脚本](collection_options.py) · [逐轮样本](results/collection_options.json)

## 运行、整理与导出成本

同进程随机顺序测 9 轮。全程含启动采集、运行、停止整理、汇总和临时文件写入，排除构造采集器、关闭文件与 fsync。运行列仅计业务。标记组的基础栈仍覆盖用户代码，目录和全量组的基础栈服从各自范围。所有扩展均包含基础栈。

| 配置 | 短调用运行 | 短调用全程 | 日志运行 | 日志全程 | 日志基础栈 | 日志事件 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 无采集 | 6.827 ms | 6.829 ms | 7.043 ms | 7.044 ms | 0 条调用栈 | 0 个执行段 |
| 仅基础栈 C | 9.806 ms | 9.980 ms | 7.031 ms | 7.172 ms | 2 条调用栈 | 0 个执行段 |
| 全量计时 C | 14.066 ms | 206.900 ms | 7.041 ms | 7.460 ms | 4 条调用栈 | 251 个执行段 |
| 目录计时 C | 13.996 ms | 212.092 ms | 7.051 ms | 7.499 ms | 2 条调用栈 | 250 个执行段 |
| 标记计时 Python | 593.997 ms | 781.946 ms | 18.500 ms | 18.992 ms | 3 条调用栈 | 250 个执行段 |
| 标记计时 C | 13.931 ms | 203.544 ms | 6.991 ms | 7.454 ms | 3 条调用栈 | 250 个执行段 |
| 标记调用流 C | 12.738 ms | 154.426 ms | 7.011 ms | 7.414 ms | 3 条调用栈 | 250 个执行段 |

标记计时 C 组保留 200,001 个短函数执行段，业务运行耗时 13.931 ms，含整理与导出的全程耗时 203.544 ms。相同配置下，日志处理只产生 250 个执行段，运行耗时 6.991 ms，全程耗时 7.454 ms。高频短调用应同时看运行与导出成本。

[复现脚本](recording_costs.py) · [逐轮样本](results/recording_costs.json)

## 复现

在仓库根目录使用支持两种 C 扩展的 CPython 3.12 环境，保持 Python 断言开启。

```bash
python -m pip install 'setuptools>=68' wheel
python setup.py build_ext --inplace
python tests/performance/collection_options.py > collection_options-run.json
python tests/performance/recording_costs.py > recording_costs-run.json
base=$(mktemp -d)
git archive 16c99ac | tar -xf - -C "$base"
(cd "$base" && python setup.py build_ext --inplace)
python tests/performance/version_comparison.py --baseline "$base" > version_comparison-run.json
```
