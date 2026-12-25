# 技术架构

```mermaid
flowchart TB
    CLI["命令行 / Python API"] --> Recorder["Recorder"]
    Recorder --> Scope["用户代码 / 指定目录 / 全部"]
    Scope --> Python["Python 过滤器"]
    Scope --> Native["C 过滤器"]
    Python --> Hits["采集帧链与调用位置，累计命中次数"]
    Native --> Hits
    Hits --> Text["多行文本 / 单行文本"]
    Hits --> JSON["callwatch/1"]
```

## 入口与范围

[命令行](../callwatch/cli.py) 解析配置并创建 [Recorder](../callwatch/recorder.py)。默认按用户代码采集，显式目录通过[范围匹配器](../callwatch/matcher.py)判断函数定义文件是否在目录内。`--all` 关闭范围过滤。触发采栈后，记录器沿当前帧向外回溯，保留范围之外的调用者，默认隐藏工具自身与导入引导帧。

## 过滤器

命令行自动选择过滤器的顺序为 `c_native`、`c_portable`、`python`，实际选择见报告的 `filter`。

- [原生过滤器](../callwatch/_callwatch.c) 缓存代码对象的范围判断。在支持 `sys.monitoring` 的解释器上监听函数进入和恢复。旧版解释器或设置 `CALLWATCH_PROFILE=1` 时使用 profile 回调。
- Python 过滤器通过 `sys.setprofile` 收集调用，停止时恢复之前的回调。

## 栈去重与计数

去重范围包含 PID 和原生 TID：同一帧链在不同线程中分别保留和计数。Python 过滤器将 `(pid, tid)` 加入栈键，C 过滤器在栈哈希生成后混入 PID/TID。C 结果在停止后合并显示帧时仍保留 PID/TID，避免再次跨线程合并。新栈回调在实际命中的线程中创建 `Hit`，记录当前 PID/TID。

默认合并重复栈并累计命中次数。Python 过滤器用范围内各帧的代码对象标识与行号生成键。C 过滤器用代码对象与字节码偏移计算 64 位栈哈希。两者都用零值代表范围外的帧，因此这些帧的数量和位置仍会影响去重。

C 过滤器只在首次遇到某个键时将栈交给 Python，停止时再按显示帧的路径、行号和函数名合并计数。`--max-hits` 按 C 侧的键计数，最终展示的栈数可能小于上限。`--no-dedupe` 让两个后端都逐次保留栈。

## 输出

Python 过滤器可在命中时输出文本，C 过滤器停止后输出文本。JSON 统一在停止后写出。字段含义和示例见[报告格式](report-format.md)。

[返回文档目录](index.md)
