# Contributing

感谢改进 PaperRAG。请先创建 Issue 描述问题、样例 PDF 类型、预期行为和隐私影响，再提交聚焦单一问题的 PR。

## 本地检查

```powershell
.\.venv\Scripts\pip.exe install -r requirements-dev.txt
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\python.exe -m pytest -q
```

涉及检索算法时，请同时更新 `evals/golden_retrieval.json` 并附 Hit@K/MRR 前后结果。涉及索引 payload、chunk、解析器或 embedding 模型时，必须更新索引 schema/parser 版本并说明迁移行为。不要提交论文、索引、API Key、日志或用户批注。

新依赖必须说明许可证、包体积和离线影响。UI 修改应提供截图，并验证窄屏、无文本 PDF、长标题和多论文选择。
