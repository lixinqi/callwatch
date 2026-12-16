# 从基础调用栈迁移

原有命令和 `callwatch/1` 解析器可以继续使用。引入扩展时，先在固定输入上对照同一目录范围、过滤器、深度和记录额度。

```python
def read_stacks(report):
    if report["format"] == "callwatch/1":
        return report
    return report["stacks"]
```

这段函数适用于完整 JSON。比较 `hits` 的帧链、调用位置和次数，额外字段通过 `features` 判断。若切换为局部标记，事件数可以少于基础栈命中次数。启用扩展后的 `--strict` 检查事件是否命中。

开发中的版本可能共享包版本号。复现实验时记录 Git 提交、Python 版本、实际后端与运行参数。报告协议按 [format](report-format.md) 判读，独立于软件版本。

[返回文档目录](index.md)
