# 变更记录

## Unreleased

### 兼容性变化

- 每条 `hit` 新增 `pid` 和操作系统原生 `tid`，文本输出也显示两者；相同栈按进程和线程分别去重、计数。格式标识仍为 `callwatch/1`，当前 schema 要求这两个字段；使用严格字段校验的消费者需同步 schema。

- 移除逐次事件采集、函数标记、插件和 Trace 导出。原有栈选项和 `callwatch/1` 报告格式保持不变。使用过扩展功能的用户请参阅[迁移指南](docs/migration.md)。

### 文档与修复

- [使用指南](docs/index.md)、[可运行示例](examples/)和[性能对照](tests/performance/README.md)随代码维护。
- 停止 Python 过滤器时恢复先前的 profile 回调。旧版解释器下补充可识别的方法限定名。
