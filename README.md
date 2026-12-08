# 澄渡 · Sumiwataru

**清澄灵气流日语轻小说 EPUB 翻译器 · `v2.2.0`**  
*High-Speed, High-Literary-Quality Japanese Light Novel Whole-Book AI Translation Workbench (EPUB & TXT)* · [更新日志 (CHANGELOG)](CHANGELOG.md)

**澄渡 · Sumiwataru**（仓库名 `sumiwataru`）是一款面向日语轻小说整本翻译的开源工作台，兼顾**工业级并发吞吐**与**清澈灵动的中文文学语感**。针对不同使用习惯，项目原生提供**双版本使用形态**：

---

## 双版本架构一览 (Dual Editions)

### 1. 桌面客户端 EXE 版（支持个人 API）
适合拥有个人大模型 API 或本地推理服务的用户，开箱即用：
- **13 项内置服务商预设（涵盖 12+ 主流平台）**：一键切换 **DeepSeek、OpenAI、Google Gemini（OpenAI 兼容）、Anthropic Claude（原生 Messages API）、硅基流动 SiliconFlow、火山方舟 Volcengine Ark、阿里百炼 / Qwen、智谱 GLM、Moonshot Kimi、OpenRouter、本地 Ollama、vLLM / SakuraLLM** 以及 **Custom 自定义端点**。
- **多配置档案库与 5 阶段分层配模**：界面遮罩保护密钥并原子管理多套本地 API 档案（`profiles.json`），支持分别指定 `extract` / `draft` / `polish` / `critic` / `lore` 模型，支持代理、RPS 限流与一键测试连接/拉取模型列表。
- **官方设定优先联网检索**：在 AI 译前并发检索 **Bangumi、Wikipedia（`ja -> zh` 跨语言链接 & 中文维基）、萌娘百科、Bing / DuckDuckGo**，优先锁定官方人名、书名与专有道具译名。
- **5 大桌面功能页面**：翻译工作台（拖拽导入 EPUB/TXT、章节勾选、并发滑块 `1–16`、实时双语流与 `字/秒` / ETA 遥测）、API 与模型配置、词表与联网设定（双表管理 + 来源徽章 + JSON/CSV 导入导出）、双语校对与导出（QA 筛选 + 仅重打包）、高级设置与智能体工作流包导出。
- **整本 EPUB / TXT 无损导出**：自动剥离 `<ruby><rt>` 假名注音、保留 `<img>`/`<svg>`/`<br>`/`<em>` 内联排版，自动将日版竖排（`vertical-rl` / `rtl`）转为中文横排（`horizontal-tb` / `ltr`），支持日汉双语对照与自动生成 `qa_report.md`。

### 2. 智能体原生工作流版（免额外 API Key，订阅智能体直接使用）
适合已订阅 **Antigravity / Claude Code / Codex CLI / Cursor / OpenClaw** 的用户，**无需购买额外第三方 API Key**：
- 仓库内置通用 `SKILL.md`（同步配置于 `skills/sumiwataru-translate/`、`.claude/skills/sumiwataru-translate/`、`.agents/skills/sumiwataru-translate/`）与纯 Python 标准库 **MCP 服务（`sumiwataru` / `sumiwataru-mcp`）**及 **`agent` CLI**。
- 由您订阅的智能体直接接管全流程：`init_book` 解包切分 → 梳理人物/疑难术语并调用 `lookup_official_lore` 优先核查官方译名 → `update_glossary` 锁定词表 → 循环 `get_next_translation_batch` 与 `submit_translation_batch` 按「清澄灵气流（简·信·达·雅 × 轻小说灵魂五感）」逐批翻译并同步核查 `qa_issues` 与七类 `style_hints` 双重回执 → `pack_translated_book` 导出横排中文成书。
- 接入示例见 [智能体工作流](docs/AGENT_WORKFLOW.md)。两章原创短篇《掌心》展示了改口、跨章物件和一句省略主语的托付。[日中对照试读](docs/examples/palm-bilingual.txt)

## 整本翻译与实测

默认的 `turbo` 和 `precision` 会先并发抽取设定，按原书顺序采纳候选译名，再逐章翻译。开新章时，译者能读到上一章结尾的日文和定稿中文。除最近三章摘要外，当人物或物件再次出现，还可带回最多两段相关的早期摘要。长章按顺序分段归纳，中部发生的事件也会交给摘要模型。

章末交接需要等待前一章完成。对可独立阅读的章节，可关闭 `pipeline.enable_chapter_summary` 以启用章间并发。每章内部按原文顺序翻译。模型漏回段落或返回空值时，程序只补请求有问题的段落。校对过的段落和有效的阶段译文会保存在断点里。

| 同输入离线回归 | v1.0.1 | v2.2.0 |
| --- | ---: | ---: |
| 首次模型响应中故意漏回或损坏的 100 段，经流程恢复为参考译文 | 0/100 | 100/100 |
| 检出的样文问题（误用锁定译名、时长误译、对白漏引号、引号颠倒、抹平改口、把推测写成断言） | 0/6 | 6/6 |
| 对修订后样文的误报 | 0 | 0 |

故障样本各含 25 个缺失键、仅含空白的字符串、空值和数组值。测试模型在第二次请求时返回正确译文。译文的叙述视角、人物口吻和停顿，可对读试读原文与中文自行评判。复现用例见 [整本翻译回归测试](tests/test_book_continuity.py)。

---

## 为什么又快又不降质？(Architecture & Speed Design)

传统小说翻译脚本往往陷入两个极端：单线程三阶段（初译→润色→终审）整本书动辄请求数千次、耗时极长；而简单单轮直译又容易丢主语、人名译法前后矛盾、充满“翻译腔”。Sumiwataru 通过五项工程设计同时解决速度与质感问题：

1. **Phase 1 全书并发建档（文体圣经 + 角色别名声纹）+ 官方设定先锁后译**
   - 流水线首先使用 `ThreadPoolExecutor` 并发扫描各章节（按 `14,000` 字符重叠滑动窗口抽取），在提炼角色档案（译名、常见简称 `aliases`、性别、自称、说话口吻）与疑难词条的同时，同步沉淀**全书文体定调档案（`style_profile`：题材空气感、主视角独白温度、对白节奏、人物互称规则、反复意象与双关）**；词表筛选自动支持简称与日语姓名切分匹配，避免简称段落丢失角色声纹。
   - 随后由 `LoreSearcher` 并发查询 **Bangumi（轻小说 + 动画角色兜底）/ Wikipedia（`ja -> zh` + `variant=zh-cn` 自动转简体 + 18,000 字空格容忍扫描）/ 萌娘百科 / 搜索引擎** 并缓存至 `lore_cache.json`，结合无 LLM 置信度护栏过滤噪音，在正文开译前锁定官方定译。
2. **双限场景分块 + 正向清澄精译 + 假朋友硬检与精准门控终审（Quality-Gated Critic）**
   - 分块采用**字符上限（默认 `1600`）+ 段落上限（自动折算 ~33 段/块）+ 场景/对话边界切分**，配合 5 段日汉双语滚动上下文与 2 段只读后文预览，既保住完整场景呼吸感，又避免对话密集章后半段注意力衰减。
   - 默认 `turbo` 模式直接调用高质量 `polish` 模型（而非低配 `draft` 模型），通过轻量正向的 `build_fused_translate_prompts` 与四大预设内置的高质感正向语感示范直出清透灵动的中文轻小说译文。
   - 译后立即经过零成本确定性硬质检 `check_paragraph_qa`（含假名边界保护防止 `アキ` 误撞 `アキレス腱`、纯汉字短题免误报、以及 `お湯→汤水` / `床→睡床` / `手紙→手纸` 等**日汉假朋友硬检**）与文风诊断 `collect_style_hints`（精准识别日式因果倒装 `，是因为……`、`我是……的`、`睁开眼皮`、密集“的”字链、器物“它们”、死板舞台腔与老气书面词等病灶，并保护正常中文文学表达零误伤），自动触发 Critic 按“只修真病、护住文气”原则微调，并通过不劣化门控守住底线。
3. **三模式按需切换**
   | 模式 | 翻译阶段 | Critic 终审策略 | 适用场景 |
   | --- | --- | --- | --- |
   | `turbo`（默认推荐） | Phase 1 并发抽词+联网定名 → 融合精译 | 质量门控精准触发（`targeted`） | 兼顾整本极速吞吐与文学质感 |
   | `precision` | Phase 1 并发抽词+联网定名 → Draft 初译 → Polish 润色 | 默认全块复核 | 追求极致逐句雕琢与三阶校审 |
   | `fast` | Phase 1（按配置）→ 单阶融合直出 + 标点 QA | 关闭 | 极速草翻或本地小参数模型试读 |
4. **高并发连接池与自适应流控 (`LLMClient`)**
   - 内置 `requests.Session` + `HTTPAdapter(pool_connections=64, pool_maxsize=64)` 复用长连接，支持线程安全 RPS 限流，并在 429 / 5xx 响应时遵循 `Retry-After` 与指数退避抖动重试。
5. **原子断点续传与 80ms 界面节流**
   - 每完成一个分块即通过临时文件 + `os.replace` 原子写入章节缓存，中断重开秒级续传；GUI 采用 80ms 环形缓冲区合并信号推送（`CoalescedDispatcher`），16 线程并发吐字时界面依然丝滑响应。

---

## 内置文风预设 (`style.presets`)

| 预设 ID | 名称 | 核心风格 |
| --- | --- | --- |
| `lucid_grace`（默认） | **清澄灵气流（清透灵动 · 呼吸留白）** | 以极简正向文学心法立骨，融合简·信·达·雅与轻小说呼吸感：落笔见画面光影与微动作、承前省主语、对白听声辨人、单行留白自然克制，清澈透亮而零翻译疙瘩 |
| `crisp_modern` | **清爽现代流（轻快白话 · 鲜活日常感）** | 零冗余介词、短句推进、鲜活年轻的日常口语，严守事实细节、吐槽节奏与青春轻快呼吸 |
| `literary_cinematic` | **文学电影感（分镜留白 · 清冷余韵）** | 强化景别视线切换与声光触感微动作，长短句错落卡点、克制留白，严禁伪文艺煽情与舞台腔 |
| `snappy_banter` | **轻快吐槽流（漫才接梗 · 反差糖刀）** | 装傻与吐槽语序脆爽落点、青春尾音分寸不油腻，守住单行反差卡点，正经糖刀桥段稳准收束 |

还可在 `config.yaml` 或界面中通过 `custom_principles` 追加自定义文风要求。

---

## 项目架构 (Project Layout)

```text
.
├── gui_main.py                          # 桌面端 GUI 启动入口 (PyQt6)
├── translate_epub.py                    # 统一 CLI 入口（整本翻译 / gui / agent / mcp）
├── config.yaml                          # 默认流水线、排版、检索、标点与文风配置
├── requirements.txt                     # 精简核心依赖 (PyQt6 / lxml / PyYAML / requests / filelock)
├── pyproject.toml                       # 包配置与控制台/GUI 入口脚本定义 (sumiwataru-mcp / sumiwataru-gui)
├── CHANGELOG.md                         # 版本演进与更新日志 (v2.2.0 / v2.1.0 / v1.0.1 / v1.0.0)
├── .env.example                         # 个人 API 与分层配模环境变量模板
├── sumiwataru/
│   ├── __init__.py                      # 包导出与版本信息 (APP_NAME / APP_SUBTITLE)
│   ├── config.py                        # 13 服务商预设、配置合并、纯标准库 .env 与多档案管理
│   ├── epub_io.py                       # 纯 lxml EPUB/TXT 解析、去注音、横排转换与打包
│   ├── state.py                         # 线程安全 WorkState、glossary v2 与原子断点缓存
│   ├── prompts.py                       # 抽词、官方译名消歧、融合译/三阶译/摘要提示词构建
│   ├── postprocess.py                   # 中文标点规范化、段落 QA、七类文风诊断 (`collect_style_hints`) 与 Critic 质量门控
│   ├── lore_search.py                   # Bangumi / Wikipedia / 萌娘百科 / 搜索并发官方考据
│   ├── llm_client.py                    # OpenAI 兼容 & Anthropic 原生客户端（连接池/退避/统计）
│   ├── pipeline.py                      # 并发 TranslationRunner（turbo/precision/fast）与 QA 报告
│   ├── agent_workflow.py                # 订阅智能体零 API Key 工作流核心引擎（含 `qa_issues` 与 `style_hints` 双回执）
│   ├── mcp_server.py                    # 纯 Python 标准库 Stdio JSON-RPC 2.0 MCP 服务端
│   └── gui/                             # PyQt6 桌面端 5 页面与 80ms 节流异步线程框架
├── skills/sumiwataru-translate/SKILL.md # 通用智能体技能文档 (OpenClaw / Agent CLI)
├── .claude/skills/sumiwataru-translate/SKILL.md  # Claude Code 自动发现技能
├── .agents/skills/sumiwataru-translate/SKILL.md  # Antigravity / Codex 自动发现技能
├── docs/AGENT_WORKFLOW.md               # Claude Code / Codex / Antigravity / Cursor MCP 接入指南
├── packaging/
│   ├── sumiwataru.spec                  # PyInstaller 桌面端 Sumiwataru.exe (--onefile --windowed) 打包配置
│   ├── sumiwataru_cli.spec              # PyInstaller 命令行端 Sumiwataru-CLI.exe (--onefile --console) 打包配置
│   └── build_exe.ps1                    # Windows 一键构建 dist/Sumiwataru.exe 与 dist/Sumiwataru-CLI.exe 脚本
└── .github/workflows/build-windows-exe.yml       # GitHub Actions 自动构建并发布 GUI + CLI 双端 EXE
```

---

## 快速开始 (Quickstart)

### 方式一：下载 GitHub Actions 构建的 Windows EXE / 源码运行桌面 GUI（个人 API 版）

1. **直接下载运行 `Sumiwataru.exe` 与 `Sumiwataru-CLI.exe`（推荐 Windows 用户）**
   - **Releases 正式版下载**：前往 [sgsjsgzy-commits/sumiwataru Releases](https://github.com/sgsjsgzy-commits/sumiwataru/releases) 下载最新正式版打包产物：
     - **`Sumiwataru.exe`**：桌面图形工作台，双击即可运行，在「API 与模型配置」页面选择服务商预设并填入您的 API Key。
     - **`Sumiwataru-CLI.exe`**：免 Python 环境的独立命令行/智能体/MCP 可执行文件（支持直译、`-V`、`agent`、`mcp` 子命令）。
   - **Actions 最新构建产物下载 / 手动触发**：
     - 仓库已内置 [`.github/workflows/build-windows-exe.yml`](.github/workflows/build-windows-exe.yml)。
     - 打开 GitHub 仓库的 **Actions → Build Windows EXE**：每次推送 `v*` 标签（如 `git tag v2.2.0 && git push origin v2.2.0`）会自动验证全部单元测试、同时构建 `Sumiwataru.exe` 与 `Sumiwataru-CLI.exe` 并自动附加到 Release；也可在 Actions 页面点击 **Run workflow** 手动触发构建并下载 `Sumiwataru-Windows-x64` 产物压缩包。
2. **源码运行桌面客户端**
   ```bash
   git clone https://github.com/sgsjsgzy-commits/sumiwataru.git
   cd sumiwataru

   python -m venv .venv
   # Windows: .venv\Scripts\activate
   # Linux/macOS: source .venv/bin/activate
   pip install -r requirements.txt

   python gui_main.py
   # 或使用统一入口：
   python translate_epub.py gui
   ```
3. **本地自行构建单文件 `Sumiwataru.exe` 与 `Sumiwataru-CLI.exe`**
   ```powershell
   pip install pyinstaller
   powershell -ExecutionPolicy Bypass -File packaging/build_exe.ps1
   # 输出产物：dist/Sumiwataru.exe（桌面端）与 dist/Sumiwataru-CLI.exe（命令行/Agent/MCP 端）
   # 如需单独构建其一，可传 -Target Gui 或 -Target Cli
   ```

---

### 方式二：个人 API 命令行模式 (`translate_epub.py`)

```bash
pip install -r requirements.txt
cp .env.example .env   # 填入 LLM_PROVIDER / LLM_API_KEY / LLM_BASE_URL / LLM_MODEL*

# 1. 默认 Turbo 模式整本翻译（支持 .epub 与 .txt，自动断点续传）
python translate_epub.py novel.epub -o novel_zh.epub

# 2. 仅抽取全书人物与术语表，并优先联网核查官方译名
python translate_epub.py novel.epub --extract-only

# 3. 试跑第 1-2 章，输出日汉双语对照，并发数设为 8
python translate_epub.py novel.epub --chapters 1-2 --bilingual --concurrency 8

# 4. 使用完整三阶精译模式 + 指定已保存 API 档案
python translate_epub.py novel.epub --mode precision --profile my_claude

# 5. 命令行临时覆盖模型/端点（兼容 v4 常用参数）
python translate_epub.py novel.txt -o novel_zh.txt --preset snappy_banter --no-web-search
```

常用参数说明：
- `--mode {turbo,precision,fast}`：流水线模式（默认 `turbo`）
- `--concurrency N`：并发线程数（默认 `6`）
- `--preset <id>`：切换文风预设（`lucid_grace` / `crisp_modern` / `literary_cinematic` / `snappy_banter`）
- `--chapters <spec>`：只处理指定 1-based 章节，如 `1` 或 `1-3,5`
- `--extract-only`：仅抽词并查官方译名，不翻译正文
- `--bilingual`：输出日汉双语对照
- `--no-web-search`：禁用联网官方设定检索
- `--no-horizontal`：保留原 EPUB 排版方向，不强制转中文横排
- `--critic-mode {targeted,all,off}` / `--no-polish` / `--no-critic`：控制润色与终审策略
- `--no-chapter-summary` / `--parallel-chapters` / `--chunk-max-chars N`：关闭跨章摘要或启用多章并行连贯模式（携带 Phase 1.5 全书叙事骨架），或覆盖单分块最大字符数（默认 `1600`）
- `--profile` / `--api-key` / `--base-url` / `--protocol {openai,anthropic}` / `--model` / `--proxy` / `--rps`：灵活覆盖 API 配置
- `-V` / `--version`：打印当前版本号（如 `澄渡 · Sumiwataru v2.2.0`）

---

### 方式三：智能体原生工作流（免 API Key）

已安装或订阅 **Claude Code / Codex CLI / Antigravity / Cursor / OpenClaw** 的用户，只需在客户端中注册 `sumiwataru` MCP 服务（运行 `python -m sumiwataru.mcp_server` 或 `python translate_epub.py mcp`），即可在对话中直接让智能体使用内置 `SKILL.md` 完成整本翻译：

```json
{
  "mcpServers": {
    "sumiwataru": {
      "command": "python",
      "args": ["-m", "sumiwataru.mcp_server"],
      "cwd": "/path/to/sumiwataru",
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

完整的多客户端配置片段（Claude Code / Codex TOML / Antigravity / Cursor）与 `translate_epub.py agent` 命令行示例，请阅读 **[docs/AGENT_WORKFLOW.md](docs/AGENT_WORKFLOW.md)**。

---

## 配置与输出产物说明 (Configuration & Outputs)

- **配置文件 `config.yaml`**：控制 `pipeline`（模式、并发、双限分块 `chunk_max_chars: 1600` / `chunk_max_paragraphs`、上下文窗 `context_window_paragraphs: 5`、后文预览 `lookahead_paragraphs: 2`、各阶段温度）、`epub`（`strip_furigana`、`force_horizontal`、`bilingual`、`target_lang`）、`search`（联网数据源 `bangumi`/`wikipedia`/`moegirl`/`bing`/`ddg`、超时与代理）、`punctuation`（直角引号转弯引号、心理独白括号、破折号/省略号规整）与 `style` 文风预设。
- **API 档案与环境变量**：
  - 环境变量模板见 [`.env.example`](.env.example)，使用纯标准库解析 `.env`，无需强制安装 `python-dotenv`。
  - GUI 保存的多组 API 档案默认存放于当前目录 `./profiles.json`（若存在）或 `~/.sumiwataru/profiles.json`，亦可通过 `SUMIWATARU_PROFILES_PATH` 自定义路径。
- **工作目录 `work/<书名>/`**：
  - `source.json` 记录原书指纹和 EPUB 注音设置，防止同名书或不同修订版串用断点。首次打开旧工作区时会核对保存的原文。
  - `glossary.json`：v2 结构化词表（含人物性别/自称/口吻、术语分类、来源标记 `official_web`/`user`/`ai`、证据 URL、人工锁定状态 `locked` 与章节摘要）
  - `lore_cache.json`：联网官方译名检索缓存
  - `qa_report.md`：自动排版与质检报告（列出疑似残留假名、未闭合双引号、残留 `「」`/`『』` 或异常长度比段落）
