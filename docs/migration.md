# 迁移到调用栈报告

原有栈命令和 `callwatch/1` 解析器可以继续使用。若之前启用了逐次事件采集，需要调整以下几处。

- **命令行**　删除 `--flow`、`--duration` 和 `--metadata`。需要 JSON 时显式指定 `-f json`。若要逐次保留调用栈，增加 `--no-dedupe`。
- **Python**　移除 `@watch`、`watch(fn)` 等标记和相关导入。将 `EventRecorder` 替换为 [Recorder](python-api.md)，按目录选择范围，用 `try/finally` 确保停止采集。
- **报告**　新报告直接从顶层读取 `hits` 和 `stats`。历史 `callwatch/events-1` 文件中的 `stacks` 对象已经是完整的 `callwatch/1` 报告，可以单独保存。

调用栈保留调用位置、帧链和命中次数。需要首个输入输出样本时可以开启 [`--io`](report-format.md)。依赖耗时、逐次参数摘要、插件字段或 Trace 导出的分析程序仍需使用对应的历史版本。

[返回文档目录](index.md)
