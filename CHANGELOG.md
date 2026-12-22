# 变更记录

## Unreleased

### 新增

- 可选 `--io` 或 `Recorder(..., io=True)` 按函数记录首次命中的输入输出元信息，默认关闭。多条调用栈用 `io_ref` 共享同一份样本，栈去重和计数规则不变。详见[报告格式](docs/report-format.md)。

### 兼容性变化

- 移除逐次事件采集、函数标记、插件和 Trace 导出。原有栈选项和 `callwatch/1` 报告格式保持不变。使用过扩展功能的用户请参阅[迁移指南](docs/migration.md)。

### 文档与修复

- [使用指南](docs/index.md)、[可运行示例](examples/)和[性能对照](tests/performance/README.md)随代码维护。
- 停止 Python 过滤器时恢复先前的 profile 回调。旧版解释器下补充可识别的方法限定名。
