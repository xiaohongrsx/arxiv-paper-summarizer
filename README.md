# PDF Paper Summarizer

在浏览器里打开一个 **PDF 标签页**，右键一点，就能把 PDF 暂存到本地，调用 Cursor Agent 生成中文翻译与结构化笔记，并把三份文件自动归档到你的 `paper` 三级目录中。

当前版本支持：

- arXiv 的直接 PDF 标签页
- 任意网站的直接 PDF 标签页
- 本地 `file:///...pdf` PDF 标签页（需开启扩展的文件网址访问权限）

当前版本**不**支持：

- 论文落地页自动解析 PDF 链接
- 普通网页内嵌 PDF 自动提取

## 功能

- **一键触发**：在当前 PDF 标签页右键，点击 **"用 Cursor 总结这个 PDF"**
- **自动暂存**：远程 PDF 自动下载到 staging 目录，本地 PDF 自动复制到 staging 目录
- **AI 总结**：通过 Cursor Agent CLI 调用 `summarize-paper` skill
- **自动归档**：Agent 基于论文内容把 PDF、翻译版、提炼版一起归入 `paper/一级/二级/三级`
- **自动重命名**：如果原始文件名不是论文标题，自动重命名为真实标题
- **状态可追踪**：终端 dashboard、`/status/{task_id}`、`/history` 都会显示任务状态和最终归档路径

## 工作原理

```text
Chrome 扩展 (当前 PDF 标签页)
    ↓ HTTP POST
本地 Python 服务 (localhost:18090)
    ↓ 下载或复制 PDF → staging 目录
    ↓ 调用 Cursor Agent CLI
Cursor AI (summarize-paper skill)
    ↓ 读取论文内容
    ↓ 决定三级目录并归档
paper/level1/level2/level3/
    ├── 论文标题.pdf
    ├── 论文标题.md
    └── 论文标题_summary.md
```

## 前置要求

- [Python](https://www.python.org/) 3.10+
- [Cursor IDE](https://cursor.com/)
- [Cursor Agent CLI](https://cursor.com/docs/cli/overview)
- Chrome / Edge 浏览器

## 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/yourname/arxiv-paper-summarizer.git
cd arxiv-paper-summarizer
```

### 2. 安装 Cursor Agent CLI

**Windows (PowerShell)：**

```powershell
irm 'https://cursor.com/install?win32=true' | iex
```

**macOS / Linux：**

```bash
curl https://cursor.com/install -fsSL | bash
```

验证安装：

```bash
agent --version
```

### 3. 安装 Cursor Skill

把 `skill/` 目录复制到 Cursor 的 skills 目录：

**Windows：**

```powershell
Copy-Item -Recurse skill "$env:USERPROFILE\.cursor\skills\summarize-paper"
```

**macOS / Linux：**

```bash
cp -r skill/ ~/.cursor/skills/summarize-paper
```

如果你已经有自己的 `summarize-paper` skill，可以直接覆盖更新。

### 4. 配置

复制配置模板并编辑：

```bash
cp config.example.json config.json
```

推荐配置：

```json
{
  "paper_dir": "D:\\Tsinghua\\thunlp\\paper",
  "staging_dir": "D:\\Tsinghua\\thunlp\\arxiv-paper-summarizer\\.tmp\\tasks",
  "cursor_workspace": "D:\\Tsinghua\\thunlp",
  "server_port": 18090,
  "agent_command": "agent",
  "agent_model": "sonnet-4"
}
```

| 字段 | 说明 | 示例 |
|------|------|------|
| `paper_dir` | 最终论文库根目录，Agent 会把文件归到三级目录下 | `D:\\Research\\paper` |
| `staging_dir` | PDF 下载与任务结果清单的暂存目录；不填则默认用仓库内 `.tmp/tasks` | `D:\\Research\\arxiv-paper-summarizer\\.tmp\\tasks` |
| `cursor_workspace` | Cursor Agent 的工作目录 | `D:\\Research` |
| `server_port` | 本地服务端口 | `18090` |
| `agent_command` | Cursor Agent CLI 命令名 | `agent` |
| `agent_model` | Agent 使用的模型，留空则用账户默认模型 | `sonnet-4` |

### 5. 安装 Python 依赖并启动服务

```bash
pip install -r server/requirements.txt
```

**Windows：**

```powershell
.\server\start_server.bat
```

**macOS / Linux：**

```bash
bash server/start_server.sh
```

看到以下输出说明启动成功：

```text
Paper dir:    D:\Tsinghua\thunlp\paper
Staging dir:  D:\Tsinghua\thunlp\arxiv-paper-summarizer\.tmp\tasks
Workspace:    D:\Tsinghua\thunlp
Listening on  http://127.0.0.1:18090
```

### 6. 加载 Chrome 扩展

1. 打开 `chrome://extensions`（Edge 为 `edge://extensions`）
2. 开启 **开发者模式**
3. 点击 **加载已解压的扩展程序**
4. 选择本仓库的 `chrome-extension/` 目录
5. 如果你要处理本地 `file:///...pdf`，在扩展详情页开启 **允许访问文件网址**（Allow access to file URLs）

## 使用方法

1. 确保本地 Python 服务正在运行
2. 在浏览器中打开一个**直接 PDF URL** 标签页，或一个本地 `file:///...pdf` 标签页
3. 右键，点击 **"用 Cursor 总结这个 PDF"**
4. 浏览器会提示任务已启动
5. 等待 Cursor Agent 完成后，文件会进入你的 `paper/一级/二级/三级` 目录

最终会有三份文件：

- `{论文标题}.pdf`
- `{论文标题}.md`
- `{论文标题}_summary.md`

## 查看任务状态

### 单个任务

```bash
curl http://localhost:18090/status/{task_id}
```

返回示例：

```json
{
  "task_id": "paper-1234567890",
  "status": "completed",
  "source_url": "https://example.com/paper.pdf",
  "source_host": "example.com",
  "original_filename": "paper.pdf",
  "filename": "Paper Title.pdf",
  "final_relative_dir": "foundation_models/training/alignment_and_sft",
  "final_pdf_path": "foundation_models/training/alignment_and_sft/Paper Title.pdf",
  "final_markdown_paths": [
    "foundation_models/training/alignment_and_sft/Paper Title.md",
    "foundation_models/training/alignment_and_sft/Paper Title_summary.md"
  ]
}
```

### 所有历史任务

```bash
curl http://localhost:18090/history
```

## 项目结构

```text
arxiv-paper-summarizer/
├── chrome-extension/       # 浏览器扩展
│   ├── manifest.json
│   ├── background.js
│   └── icons/
├── server/                 # 本地 Python 服务
│   ├── server.py
│   ├── requirements.txt
│   ├── start_server.bat
│   └── start_server.sh
├── skill/                  # Cursor summarize-paper skill
│   └── SKILL.md
├── config.example.json
├── .gitignore
├── LICENSE
└── README.md
```

## 自定义 Skill

`skill/SKILL.md` 现在支持两种模式：

- **默认同目录模式**：适合手工对单个 PDF 做总结
- **三级归档模式**：当 prompt 提供论文库根目录和 `task_result.json` 路径时，自动归到三级目录，并回写结果清单给 server

你可以继续修改 skill 的模板和分类规则，但要保持这两点：

- 三级归档模式下，PDF / 翻译版 / 提炼版必须在同一目录
- 归档结束后必须写出 `task_result.json`

## FAQ

**Q: 服务启动后右键没有菜单？**

先确认扩展已启用。右键菜单会一直存在，但只有在当前标签页 URL 本身是 PDF 时，点击后才会成功提交。

**Q: 点击后提示"不是 PDF 标签页"？**

当前版本只支持**直接 PDF URL** 标签页和本地 `file:///...pdf` 标签页。如果你打开的是论文落地页、摘要页、或网页里嵌入 PDF 的页面，还不能自动解析。

如果你打开的是本地 PDF，但仍然无法识别，请到扩展详情页开启 **允许访问文件网址**（Allow access to file URLs）。

**Q: 点击后提示"无法连接本地服务"？**

确保 `python server.py` 正在运行。可以用 `curl http://localhost:18090/health` 测试连通性。

**Q: Agent 报错或没有输出？**

1. 确认 `agent --version` 正常输出
2. 确认 `config.json` 中路径正确
3. 确认 skill 已复制到 `~/.cursor/skills/summarize-paper/`
4. 确认 `paper_dir` 可写，且 `paper/history.json` 可正常更新

**Q: 还支持 arXiv 吗？**

支持，但要打开的是 **arXiv 的 PDF 标签页**，不是 `abs` 摘要页。

**Q: 本地 Downloads 里的 PDF 可以直接处理吗？**

可以。直接在浏览器里打开本地 `file:///C:/...pdf` 后触发即可。服务会把该文件复制到 staging 目录，再走后续翻译和归档流程。

**Q: 可以让服务开机自启吗？**

Windows：将 `start_server.bat` 的快捷方式放入 `shell:startup`。

macOS / Linux：创建 systemd service 或 launchd plist。

## License

[MIT](LICENSE)
