# PaperRAG

PaperRAG 是一个 Windows 本地、证据优先的论文阅读与问答工作台。它把多个本地论文库、PDF.js 阅读器、混合检索和任意 OpenAI-compatible 模型 API 放在同一个三栏界面中。

> 当前版本：`0.9.0-alpha`。适合个人研究与演示；不是多人在线知识库，也不会替代原论文核查。

## 它解决什么问题

- 递归导入多个文件夹及其所有子文件夹中的 PDF。
- 只读发现本机 Zotero 个人库和共享群组库，索引已经下载的附件并保留 Zotero 元数据与定位链接。
- 文件哈希驱动的增量索引：新增/修改只处理变动论文，删除会同步清理文本与向量。
- 本地多语言向量检索 + BM25 + RRF 融合；回答前必须检索，并附论文与证据页码。
- Workbench 可勾选任意数量论文，输入框上方明确展示范围，并严格只在选中论文中回答。
- 随包附带 PDF.js；点击回答来源只打开对应论文，不强制跳到可能不准确的页码。
- PDF 文本滑动翻译、本地批注和 Markdown 导出。
- DeepSeek、OpenAI 或其他 OpenAI-compatible API；API Key 在 Windows 下用当前用户 DPAPI 加密。
- Chatbox 的 OpenAI-compatible 接口与 `#论文`、`#对比`、`#列出论文` 命令。

## 界面

![PaperRAG Workbench](docs/images/workbench-v8.png)

左侧论文库可折叠或整体缩略；中间阅读 PDF；右侧在当前勾选范围内问答。行点击仅打开论文，复选框才改变问答范围。

## 快速开始（Windows 安装包）

1. 下载 Release 中的 `PaperRAG-0.9.0-alpha-Windows-x64.zip` 和 `.sha256`。
2. 校验 SHA-256，完整解压，然后双击 `Install-PaperRAG.cmd`。
3. 选择 PaperRAG 安装目录；在设置页添加命名文件夹，或点击“检测 Zotero”勾选个人库/共享库。
4. 填写模型服务名称、Base URL、模型 ID 和 API Key，点击“验证并建立索引”。
5. 状态变为“已就绪”后打开 `/workbench`，或在 Chatbox 选择 `paper-rag-all`。

完整说明见 [中文使用指南](packaging/USER-GUIDE.zh-CN.md)。Release 下载后请按照 [签名与校验说明](docs/RELEASE-VERIFICATION.md) 验证 `.sig` 和 SHA-256。

## 从源码运行

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m app.indexer --paper-dir "D:\Papers" --force
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8765
```

打开 `http://127.0.0.1:8765/workbench`。首次索引会下载本地 embedding 模型。

## 索引与迁移

索引默认在 `%LOCALAPPDATA%\PaperRAG\index`，源码运行默认在 `data/index`。`index_manifest.json` 保存索引格式、解析器、嵌入模型、文件 SHA-256 和每篇论文的 chunk ID。

- 同一文件哈希不变：直接复用，不重新嵌入。
- 新增或内容改变：仅解析并嵌入该论文。
- 从论文库删除：同步删除 chunks 和 Qdrant points。
- 索引格式、解析器或 embedding 模型变化：设置页明确提示并执行一次全量迁移。
- `python -m app.indexer --force`：手动强制全量迁移。

双栏 PDF 优先使用 pypdf 的 layout 模式；异常 PDF 会记录错误并继续其余文件。扫描 PDF 在系统安装 Tesseract 与 `pdftoppm` 时启用 OCR，否则会明确记录无文本警告。

## 质量验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\evaluate_retrieval.py
```

黄金集位于 `evals/golden_retrieval.json`，报告包含 Hit@K 和 MRR。论文库或检索参数变化后应更新黄金集，不应只凭一次聊天判断质量。

## 数据边界

原始 PDF、提取文本、向量和批注保留在本机；每次问答只把检索命中的片段发送给用户选择的模型服务。滑动翻译只发送明确选中的文字。服务只监听 `127.0.0.1`，不应通过端口转发暴露到公网。完整说明见 [隐私与威胁模型](docs/PRIVACY-AND-THREAT-MODEL.md) 和 [安全策略](SECURITY.md)。

Zotero 集成以只读方式访问本机 `zotero.sqlite` 和附件路径，不修改 Zotero 数据库，也不调用 Zotero 云端 API。未在本机下载的附件会跳过并报告数量。

## 项目结构

```text
app/                 FastAPI、索引、检索、PDF 处理、批注与前端
app/static/vendor/   随包分发的 PDF.js（Apache-2.0）
evals/               检索黄金集与报告
packaging/           Windows 构建、安装、卸载和用户指南
scripts/             启动、索引和评测脚本
skills/              PaperRAG 文献证据工作流
tests/               单元与接口行为测试
```

## 开源协作

项目采用 [MIT License](LICENSE)，第三方组件说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。提交修改前请阅读 [贡献指南](CONTRIBUTING.md)，安全问题按 [SECURITY.md](SECURITY.md) 私下报告。Release 变更见 [CHANGELOG.md](CHANGELOG.md)。
