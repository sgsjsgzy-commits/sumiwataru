# 澄渡 · Sumiwataru — 订阅智能体原生工作流指南 (Agent Workflow & MCP Guide)

**澄渡 · Sumiwataru** 提供**零额外 API Key** 的智能体原生工作流：如果您已经订阅了 **Claude Code / Codex CLI / Antigravity / Cursor / OpenClaw** 等 AI 编程与通用智能体，无需购买额外大模型 API Key，即可让订阅智能体直接读取仓库内置 `SKILL.md` 并调用 `sumiwataru` MCP 服务（`sumiwataru.mcp_server` / `sumiwataru-mcp`）或 `translate_epub.py agent` CLI 完成整本轻小说翻译。

> **桌面端快捷导出**：也可以直接打开 **澄渡 · Sumiwataru** GUI 第 5 页「高级设置与智能体 (Settings)」，一键复制对应客户端配置或点击「导出智能体工作流包」。

---

## 1. 一键接入 MCP 服务 (`sumiwataru`)

Sumiwataru 的 MCP 服务端入口为 `sumiwataru.mcp_server`（纯 Python 标准库实现，零额外重依赖），也支持通过 `python translate_epub.py mcp` 或安装后的 `sumiwataru-mcp` 命令启动。

> 下方示例请将 `<PYTHON_PATH>` 替换为您的 Python 路径（如 `python` 或 `D:/apps/Python312/python.exe`），将 `<REPO_PATH>` 替换为本仓库路径。

### 1.1 Claude Code

方式 A：项目根目录 `.mcp.json`

```json
{
  "mcpServers": {
    "sumiwataru": {
      "command": "<PYTHON_PATH>",
      "args": ["-m", "sumiwataru.mcp_server"],
      "cwd": "<REPO_PATH>",
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

方式 B：CLI 一键添加

```bash
claude mcp add sumiwataru -- <PYTHON_PATH> -m sumiwataru.mcp_server
```

项目已自带 `.claude/skills/sumiwataru-translate/SKILL.md`，在 Claude Code 中打开本仓库即可自动识别技能。

---

### 1.2 Codex CLI

添加到 `~/.codex/config.toml`（或项目级 `.codex/config.toml`）：

```toml
[mcp_servers.sumiwataru]
command = "<PYTHON_PATH>"
args = ["-m", "sumiwataru.mcp_server"]
cwd = "<REPO_PATH>"

[mcp_servers.sumiwataru.env]
PYTHONUTF8 = "1"
```

---

### 1.3 Antigravity

添加到 `mcp_config.json`：

```json
{
  "mcpServers": {
    "sumiwataru": {
      "command": "<PYTHON_PATH>",
      "args": ["-m", "sumiwataru.mcp_server"],
      "cwd": "<REPO_PATH>",
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

本仓库同时内置 `.agents/skills/sumiwataru-translate/SKILL.md` 与 `skills/sumiwataru-translate/SKILL.md`，支持自动技能发现。

---

### 1.4 Cursor

添加到项目 `.cursor/mcp.json`（或全局 `~/.cursor/mcp.json`）：

```json
{
  "mcpServers": {
    "sumiwataru": {
      "command": "<PYTHON_PATH>",
      "args": ["-m", "sumiwataru.mcp_server"],
      "cwd": "<REPO_PATH>",
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

---

## 2. 暴露的 MCP 工具一览 (`sumiwataru`)

| 工具名 | 必填参数 | 可选参数 | 说明 |
| --- | --- | --- | --- |
| `init_book` | `input_path` | `work_dir`, `preset`, `strip_furigana`, `bilingual`, `chunk_max_chars` | 解包 EPUB 或按章切分 TXT，写入 `manifest.json`、章节分块与 `glossary.json` |
| `lookup_official_lore` | `work_dir` | `terms`, `max_workers` | 并发检索 Bangumi / Wikipedia (`ja->zh`) / 萌娘百科 / Bing & DDG，优先锁定官方译名 |
| `update_glossary` | `work_dir` | `characters`, `terms`, `lock` | 写入或锁定人物设定（性别/自称/口吻）与专有名词译名 |
| `get_next_translation_batch` | `work_dir` | `batch_chunks`, `chapter_href` | 拉取下一批待译段落，附带已过滤词表、前章摘要、前 5 段双语衔接与文风范例 |
| `submit_translation_batch` | `work_dir`, `chapter_href`, `translations` | `summary` | 提交 `{pid: 译文}`，自动标点规整、执行 QA 检查并原子落盘断点 |
| `get_book_status` | `work_dir` | — | 查看全书章节完成度、词表统计、官方命中数与 QA 问题计数 |
| `pack_translated_book` | `work_dir` | `output_path`, `allow_partial` | 全书译完后导出 EPUB/TXT 与 QA 报告。开启 `allow_partial` 可导出含待译原文的试读本 |

---

## 3. 完整实操流程示例

### 方式 A：直接对智能体下达对话指令（MCP 模式）

在已连接 `sumiwataru` MCP 的对话中发送类似提示词：

```text
请使用 sumiwataru-translate 技能和 sumiwataru MCP 工具，将 D:\novels\sample.epub 整本翻译成简体中文（文风采用 lucid_grace 清澄灵气流）：
1. 调用 init_book 初始化到 work/sample；
2. 先梳理人物与疑难物品/技能名称，调用 lookup_official_lore（必要时结合你的联网搜索）核查官方中文译名并调用 update_glossary 锁定；
3. 循环调用 get_next_translation_batch -> 高质量翻译 -> submit_translation_batch 提交，遇到 QA 告警立即修正，章末附上简要摘要；
4. 全部完成后调用 pack_translated_book 输出横排中文 EPUB 与 qa_report.md。
```

### 方式 B：命令行 `agent` CLI 逐步驱动（OpenClaw / 无 MCP 环境）

```bash
# 1. 初始化工作区（支持 .epub 或 .txt）
python translate_epub.py agent init novels/book.epub -w work/book --preset lucid_grace

# 2. 先联网核查书名与已知/待查人名、术语的官方中文译名
python translate_epub.py agent lookup-lore -w work/book --terms "エリス" "聖剣エクスカリバー"

# 3. 写入并锁定人设与术语表（支持 JSON 字符串或文件路径）
python translate_epub.py agent update-glossary -w work/book \
  --characters-json '{"エリス":{"zh_name":"爱丽丝","gender":"女","first_person":"あたし","speech_style":"直率元气、带一点傲娇"}}' \
  --terms-json '{"聖剣エクスカリバー":{"zh_name":"圣剑艾克斯卡利伯","category":"item"}}'

# 4. 拉取下一批待译文本与完整上下文（含 system_prompt / user_prompt / required_pids）
python translate_epub.py agent next -w work/book --batch-chunks 1

# 5. 提交该批次译文（在章末分块可附带 --summary 供下一章衔接）
python translate_epub.py agent submit -w work/book \
  --chapter-href Text/ch01.xhtml \
  --translations-file work/book/batch_out.json \
  --summary "主角在王都广场与爱丽丝重逢，得知圣剑封印松动的异变。"

# 6. 查看进度与 QA 告警统计
python translate_epub.py agent status -w work/book

# 7. 整本译完后回写打包为中文横排 EPUB/TXT + qa_report.md
python translate_epub.py agent pack -w work/book -o novels/book_zh.epub

# 译到一半时导出试读本，QA 报告逐段列出待译位置
python translate_epub.py agent pack -w work/book --allow-partial -o novels/book_preview.epub
```

---

## 4. 质量控制与断点续传说明

1. 每次提交按段落合并到磁盘上的最新断点。下次取稿时只领取连续的待译段落，可以直接接上同一块里人工校订过的前句。
2. **即时 QA 拦截**：提交结果后会当场返回 `qa_issues`（检测残留日文假名、未转换的 `「」`/`『』`、未闭合中文双引号 `“”`、空译文或疑似未翻译原文、异常长度比）。除误报外，若确为真缺陷，直接针对对应 `pid` 再次 `submit` 即可覆写修复。
3. **官方设定优先**：`update_glossary` 默认 `lock=true` 并将来源标记为 `user`（联网确认条目标记为 `official_web`），后续自动抽取绝不会覆盖已锁定的官方或人工定译。
4. 换章时可参考前章末尾的日中对照。词条重现时，`recent_summaries` 还会检索相关的早期摘要。章末的 `summary` 宜写清互称变化、物件去向、未兑现的约定以及人物此刻知道的事。修订已完成段落会使该章旧摘要失效，可在同次提交附上修订后的摘要。
5. 锁定译名、对白引号、秒数等可疑差异会在提交回执、状态统计和最终报告中出现。核对原文后可只重交相应的 PID。试读导出的 `status` 为 `partial`，并分别返回已译段数和总段数。
