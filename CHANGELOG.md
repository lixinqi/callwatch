# 变更记录

## Unreleased

### 新增

- `--flow` 记录进入顺序和同线程事件父子关系，`--duration` 记录主机耗时，`--metadata` 记录参数与返回摘要。三者可单独启用或组合。
- 支持 `@watch` 和 `watch(fn)` 筛选事件、Python 采集窗口、通用插件和 Chrome Trace 导出。
- 新增可选原生事件缓冲区与 Python 回退实现。
- [使用指南](docs/index.md)、[可运行示例](examples/)和[性能对照](tests/performance/README.md)随代码维护。
- `EventRecorder(targets=[...])` 支持独立窗口，`unwatch()` 和 `clear_watched()` 用于管理全局标记。

### 兼容性与修复

- 原有基础报告仍使用 `callwatch/1`。扩展 JSON 的 `stacks` 保留基础报告，旧解析器的接入方式见[迁移指南](docs/migration.md)。
- 统一扩展报告与 JSON Schema。修复异常展开、未结束事件、启动失败、插件退出及线程状态清理。
- 停止 Python 过滤器时恢复先前的 profile 回调。旧版解释器下补充可识别的方法限定名。
