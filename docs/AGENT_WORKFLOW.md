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
| `init_book` | `input_path` | `work_dir`, `preset`, `strip_furigana`, `bilingual`, `chunk_max_chars`, `chunk_max_paragraphs` | 解包 EPUB 或按章切分 TXT，自动识别非正文页（`toc`/`caution`/`colophon`/`reference`），按字符+段落双限与场景边界切块，写入 `manifest.json` 与 `glossary.json` |
| `scan_book_entities` | `work_dir` | `top_k` | 本地零调用快速预扫全书候选人物、高频术语、第一人称代词分布、非正文页清单与正文开篇样本，并检查是否缺失 `style_profile` |
| `lookup_official_lore` | `work_dir` | `terms`, `max_workers` | 并发检索 Bangumi（书目+动画兜底）/ Wikipedia (`ja->zh` + `zh-cn` 简繁转换) / 萌娘百科 / Bing & DDG，优先锁定官方译名 |
| `update_glossary` | `work_dir` | `characters`, `terms`, `style_profile`, `narrative_skeleton`, `lock` | 写入或锁定人物设定（含 `aliases` 常见简称/声纹/`relationship_stages`）、专有名词、全书文体档案 `style_profile` 与全书叙事骨架 `narrative_skeleton` |
| `get_next_translation_batch` | `work_dir` | `batch_chunks`, `chapter_href` | 拉取下一批待译段落，附带全书文体档案、叙事骨架、智能简称匹配分层词表、简称召回前章摘要、前 8 段双语衔接与后 3 段只读预览 |
| `submit_translation_batch` | `work_dir`, `chapter_href`, `translations` | `summary`, `reject_hard_qa`, `chapter_updates` | 提交 `{pid: 译文}`，自动标点规整、执行硬 QA（含日汉假朋友检测）与文风诊断，支持章末摘要与动态称呼/原话写回并原子落盘断点 |
| `get_book_status` | `work_dir` | — | 查看全书章节完成度、词表与 `style_profile` 建档护栏状态、官方命中数与 QA 问题计数 |
| `pack_translated_book` | `work_dir` | `output_path`, `allow_partial` | 打包前自动执行全书跨章一致性终审（目录与正文标题、跨章称谓与专名分裂），导出 EPUB/TXT 与 `qa_report.md`。开启 `allow_partial` 可导出含待译原文的试读本 |

---

## 3. 完整实操流程示例

### 方式 A：直接对智能体下达对话指令（MCP 模式）

在已连接 `sumiwataru` MCP 的对话中发送类似提示词：

```text
请使用 sumiwataru-translate 技能和 sumiwataru MCP 工具，将 D:\novels\sample.epub 整本翻译成简体中文（文风采用 lucid_grace 清澄灵气流（简信达雅 · 青春透明感））：
1. 调用 init_book 初始化到 work/sample；
2. 先梳理人物与疑难物品/技能名称，调用 lookup_official_lore（必要时结合你的联网搜索）核查官方中文译名并调用 update_glossary 锁定；
3. 循环调用 get_next_translation_batch -> 按简·信·达·雅与轻小说灵魂五感准则高质量翻译（承前省主语、禁器物“它们”、贴身脑内碎碎念、角色声纹与对手戏推拉空气感、拟声拟态分镜微动作、文库本单行卡点、双拒伪文艺套词与老气散文/死板舞台腔）-> submit_translation_batch 提交，同时自查 qa_issues 与 style_hints 告警并立即重修重交，章末附上简要摘要；
4. 全部完成后调用 pack_translated_book 输出横排中文 EPUB 与 qa_report.md。
```

### 方式 B：命令行 `agent` CLI 逐步驱动（OpenClaw / 无 MCP 环境）

```bash
# 1. 初始化工作区（支持 .epub 或 .txt）
python translate_epub.py agent init novels/book.epub -w work/book --preset lucid_grace

# 1b. 本地快速预扫全书候选人物、术语、第一人称视角与非正文页
python translate_epub.py agent scan-entities -w work/book --top-k 30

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

## 4. 文风预设、轻小说质感与七类诊断说明

### 4.1 内置文风预设与轻小说灵魂五感

| 预设 ID | 名称 | 核心定位 |
| --- | --- | --- |
| `lucid_grace`（默认） | **清澄灵气流（简信达雅 · 青春透明感）** | 贴身脑内碎碎念（自由间接引语）、遮名可辨角色声纹与推拉张力、分镜微动作、单行卡点，双拒伪文艺套词与老气散文/舞台腔 |
| `crisp_modern` | **清爽现代流（轻快白话 · 鲜活日常感）** | 零冗余介词、短句推进、干净鲜活的年轻日常口语与吐槽分寸 |
| `literary_cinematic` | **文学电影感（分镜留白 · 清冷余韵）** | 景别切换与声光触感微动作、长短句留白节拍、严禁煽情堆砌 |
| `snappy_banter` | **轻快吐槽流（漫才接梗 · 反差糖刀）** | 装傻吐槽语序落点、青春尾音分寸、单行反差卡点与糖刀稳准收束 |

### 4.2 质量控制与断点续传说明

1. 每次提交按段落合并到磁盘上的最新断点。下次取稿时只领取连续的待译段落，可以直接接上同一块里人工校订过的前句。
2. **即时 QA 拦截与七类文风诊断闭环（`qa_issues` + `style_hints`）**：提交结果后会同步返回两类自检信号——
   - `qa_issues`（`qa_issue_count`）：硬缺陷拦截（残留日文假名、未转换 `「」`/`『』`、未闭合中文双引号 `“”`、带假名边界保护的锁定译名偏差、日汉假朋友误译如 `お湯→汤水`/`床→睡床`/`手紙→手纸`、时长误译、改口/推测漂移、空译文或疑似未翻译原文、异常长度比）。
   - `style_hints`（`style_hint_count`）：轻小说文风瑕疵诊断提示——密集“的”字定语链、器物/五官“它们”或高频“它”、短段人称代词扎堆（避开原文排比与正常双人对白对手戏）、日式名词化与欧化套壳、日式语序直译（`，是因为……` / `我是……的` / `睁开眼皮` / `不知为何` / `被要求`）、比况词“似的/的样子”复沓、连环“……的话/……的时候”、伪文艺套词堆砌与死板舞台腔/译制片腔/老气书面词（如“用……的口吻说道”“发出……的声音”“那一位”“翕动/犹疑/予以”）。该诊断仅作轻小说质感润色提示，不计入硬 QA 错误数。
   - 若核对原文后确认属于真缺陷或翻译腔瑕疵，直接针对对应 `pid` 重修并再次 `submit` 即可覆写修复（如修订已收束的章节，可顺带刷新 `summary`）。
3. **官方设定优先**：`update_glossary` 默认 `lock=true` 并将来源标记为 `user`（联网确认条目标记为 `official_web`），后续自动抽取绝不会覆盖已锁定的官方或人工定译。
4. 换章时可参考前章末尾的日中对照。词条重现时，`recent_summaries` 还会检索相关的早期摘要。章末的 `summary` 宜写清互称变化、物件去向、未兑现的约定以及人物此刻知道的事。修订已完成段落会使该章旧摘要失效，可在同次提交附上修订后的摘要。
5. 锁定译名、对白引号、秒数等可疑差异会在提交回执、状态统计和最终报告中出现。核对原文后可只重交相应的 PID。试读导出的 `status` 为 `partial`，并分别返回已译段数和总段数。
