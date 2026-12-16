# 贡献指南

从仓库根目录使用独立 Python 环境。开发安装与回归检查可以连续执行。

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
```

完整协议校验可在测试环境安装 `python -m pip install "jsonschema>=4.18"`。未安装时跳过该项，运行库不依赖它。

只核对文档和示例时运行以下命令。

```bash
python -m unittest discover -s tests -p 'test_documentation.py' -v
```

## 提交前

- 文件按用途命名，变量表达对象及单位，例如 `parent_id`、`duration_ns`。业务依赖放在使用方的插件中。
- 同一个 PR 提交实现、测试、[使用指南](docs/index.md)和[变更记录](CHANGELOG.md)。行为变化同时检查 CLI 帮助、API 说明和报告字段。保留原有读者可用的迁移路径。
- README 只保留快速体验、能力矩阵和导航。图源在[架构页](docs/architecture.md)的 Mermaid 代码块中维护。
- 运行示例放在 [examples](examples/) 中。文档的 Bash 代码块中，每行使用一条独立的 Python 命令。测试会在临时目录执行采集和示例命令，无需下载依赖或访问外部服务。
- 性能实验按[复现说明](tests/performance/README.md)独立执行。提供运行环境、对照组、原始样本、单位和统计口径。日常单元测试不设置耗时阈值。

发布时将 Unreleased 的内容归入对应版本，核对包版本、变更记录及文档，并在同一提交上打标签。查看旧版本文档时使用对应的标签或提交。
