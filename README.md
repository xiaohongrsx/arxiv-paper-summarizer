# Arxiv Paper Summarizer

在 arxiv 论文页面右键一点，自动下载 PDF 并通过 Cursor AI 生成中文翻译和结构化笔记。

## 功能

- **一键触发**：在 arxiv 的 PDF 或 abs 页面右键 → "用 Cursor 总结这篇论文"
- **自动下载**：PDF 自动保存到你指定的本地目录
- **AI 总结**：通过 Cursor Agent CLI 自动生成两份 Markdown 文档
  - **翻译版**：逐节忠实中文翻译，保留公式和引用
  - **提炼版**：结构化笔记，突出研究动机、方法、实验和贡献
- **自动重命名**：PDF 文件以论文真实标题重命名

## 工作原理

```
Chrome 扩展 (右键菜单)
    ↓ HTTP POST
本地 Python 服务 (localhost:18090)
    ↓ 下载 PDF → 你的论文目录
    ↓ 调用 Cursor Agent CLI
Cursor AI (summarize-paper skill)
    → 翻译版.md + 提炼版.md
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

将 `skill/` 目录复制到 Cursor 的 skills 目录：

**Windows：**

```powershell
Copy-Item -Recurse skill "$env:USERPROFILE\.cursor\skills\summarize-paper"
```

**macOS / Linux：**

```bash
cp -r skill/ ~/.cursor/skills/summarize-paper
```

> 如果你已经有自己的 `summarize-paper` skill，可跳过此步。

### 4. 配置

复制配置模板并编辑：

```bash
cp config.example.json config.json
```

编辑 `config.json`：

```json
{
  "paper_dir": "你的论文保存目录的绝对路径",
  "cursor_workspace": "你的 Cursor 工作区目录",
  "server_port": 18090,
  "agent_command": "agent",
  "agent_model": "sonnet-4"
}
```

| 字段 | 说明 | 示例 |
|------|------|------|
| `paper_dir` | PDF 下载和 Markdown 生成的目录 | `D:\\Research\\papers` |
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

```
Paper dir:   D:\Research\papers
Workspace:   D:\Research
Listening on http://127.0.0.1:18090
```

### 6. 加载 Chrome 扩展

1. 打开 `chrome://extensions`（Edge 为 `edge://extensions`）
2. 开启右上角 **开发者模式**
3. 点击 **加载已解压的扩展程序**
4. 选择本仓库的 `chrome-extension/` 目录

## 使用方法

1. 确保本地 Python 服务正在运行
2. 在浏览器中打开任意 arxiv 论文页面（`arxiv.org/abs/...` 或 `arxiv.org/pdf/...`）
3. 右键 → 点击 **"用 Cursor 总结这篇论文"**
4. 浏览器弹出通知："论文总结已启动"
5. 等待 Cursor Agent 完成（通常 2-5 分钟），在你的论文目录下会生成：
   - `{arxiv_id}.pdf` → 自动重命名为 `{论文标题}.pdf`
   - `{论文标题}.md` — 完整中文翻译
   - `{论文标题}_summary.md` — 结构化提炼笔记

### 查看任务状态

```bash
curl http://localhost:18090/status/{arxiv_id}
```

## 项目结构

```
arxiv-paper-summarizer/
├── chrome-extension/       # Chrome 扩展
│   ├── manifest.json
│   ├── background.js
│   └── icons/
├── server/                 # 本地 Python 服务
│   ├── server.py
│   ├── requirements.txt
│   ├── start_server.bat    # Windows 启动脚本
│   └── start_server.sh     # macOS/Linux 启动脚本
├── skill/                  # Cursor summarize-paper skill
│   └── SKILL.md
├── config.example.json     # 配置模板
├── .gitignore
├── LICENSE
└── README.md
```

## 自定义 Skill

`skill/SKILL.md` 定义了论文总结的输出格式和规则。你可以自由修改：

- 调整翻译版/提炼版的模板结构
- 修改输出语言（默认中文）
- 添加/删除提炼版中的章节
- 更改文件命名规则

修改后重新复制到 `~/.cursor/skills/summarize-paper/` 即可生效。

## FAQ

**Q: 服务启动后右键没有菜单？**

确保在 `chrome://extensions` 中扩展已启用，且当前页面是 `arxiv.org` 域名下的论文页面。

**Q: 点击后提示"无法连接本地服务"？**

确保 `python server.py` 正在运行。可以用 `curl http://localhost:18090/health` 测试连通性。

**Q: Agent 报错或没有输出？**

1. 确认 `agent --version` 正常输出
2. 确认 `config.json` 中路径正确
3. 确认 skill 已复制到 `~/.cursor/skills/summarize-paper/`
4. 尝试手动运行：`agent -p "请帮我总结这篇论文 @你的论文.pdf" -d "你的工作目录"`

**Q: 支持 arxiv 以外的 PDF 吗？**

当前版本只在 arxiv.org 页面显示右键菜单。如需支持其他网站，可修改 `manifest.json` 中的 `documentUrlPatterns` 和 `background.js` 中的 URL 解析逻辑。

**Q: 可以让服务开机自启吗？**

Windows：将 `start_server.bat` 的快捷方式放入 `shell:startup` 文件夹。

macOS/Linux：创建 systemd service 或 launchd plist。

## License

[MIT](LICENSE)
