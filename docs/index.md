# Callwatch 使用与开发文档

本目录随代码提交和评审。复现历史行为时，先切换到相应的提交或发布标签，再从这里阅读对应版本。[变更记录](../CHANGELOG.md) 列出尚未发布的能力。

| 想解决的问题 | 阅读入口 |
| --- | --- |
| 如何安装、生成第一份报告并检查结果？ | [快速入门](quickstart.md) |
| 谁调用了这个函数、在哪里调用、执行了多少次？ | [使用指南](user-guide.md) |
| 如何比较两次运行记录到的调用栈？ | [比较两次运行](compare-runs.md) |
| 如何限定目录、处理深栈、传递参数和检查退出码？ | [命令行参考](cli-reference.md) |
| 如何只采集预热之后的代码？ | [Python API](python-api.md) |
| 如何解析调用栈、迁移旧分析程序？ | [报告格式](report-format.md) · [迁移指南](migration.md) |
| 如何判断数据缺失、协程恢复或多进程影响？ | [能力边界](limitations.md) |
| 如何减少开销、复现实验？ | [性能选型](performance.md) · [测试与数据](../tests/performance/README.md) |
| 如何理解采集实现、参与开发？ | [技术架构](architecture.md) · [贡献指南](../CONTRIBUTING.md) |

[返回项目首页](../README.md)
