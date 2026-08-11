PaperRAG Windows 安装包
=======================

1. 先把本 ZIP 完整解压到一个普通文件夹。
2. 双击 Install-PaperRAG.cmd，并在弹窗中选择 PaperRAG 安装目录。
3. 安装后会打开设置页；每行填写“论文库名 | 文件夹路径”，再填写 OpenAI-compatible 模型 API 和可选的 Chatbox 安装目录。
4. 程序完成索引后，会安装/打开桌面版 Chatbox 并导入“本地论文 RAG”。
5. 在 Chatbox 中选择“全部论文库”或某个命名论文库模型即可开始提问。
6. 需要停止本地服务器时，在设置页点击“关闭 PaperRAG 服务”。

集成论文工作台：
- 在设置页点击“打开论文工作台”，或访问 http://127.0.0.1:8765/workbench
- 点击左侧论文只负责在中间打开 PDF；复选框负责选择问答范围。
- 可勾选任意数量论文，输入框上方会显示已选名称；不勾选表示检索全库。
- 点击回答中的来源只打开对应论文，证据页码仍显示在来源文字中。
- 支持 PDF 文字滑动翻译、本地批注、论文库折叠和侧栏缩略。

Chatbox 精确命令：
- #列出论文
- #论文 "文件名或标题" 你的问题
- #对比 "论文A" | "论文B"（下一行填写比较问题）
- 若名称有歧义，PaperRAG 会列出候选项，不会猜测。

说明：
- 论文全文和索引保留在本机；每次仅把检索命中的证据片段发送给配置的模型 API。
- API Key 使用 Windows DPAPI 按当前 Windows 用户加密保存。
- 会递归发现子文件夹 PDF，并以文件哈希增量同步新增、修改和删除。
- 默认程序位置：%LOCALAPPDATA%\Programs\PaperRAG（安装时可修改）
- 默认索引位置：%LOCALAPPDATA%\PaperRAG\index
- 配置位置：%APPDATA%\PaperRAG
- 可从 Windows“已安装的应用”卸载 PaperRAG。
- 若 Windows SmartScreen 提示未知发布者，这是因为测试包尚未购买代码签名证书。
