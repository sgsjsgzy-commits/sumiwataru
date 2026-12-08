# 更新日志 (Changelog)

本文件记录 **澄渡 · Sumiwataru** 各版本的主要功能演进与质量修复。

## v2.2.0 (2026-12-08) — v2.2（正式版）

### 文学质感全面回归与正向语感引擎升级
- **清澄灵气流正向提示词重构 (`config.yaml`, `config.py`, `prompts.py`)**：彻底清除此前多处重复的负向禁令叠床架屋与 `避坑：` 死译负向启动（Negative Priming），默认改为精炼正向文学示范（3 组风格互补的高质感示范）；`system_prompt` 精简约 32%（`737 → 498` 字），四大预设（`lucid_grace` / `crisp_modern` / `literary_cinematic` / `snappy_banter`）恢复清澈呼吸感、光影画面与角色活人声纹。
- **场景分块与注意力配比回调 (`config.yaml`, `epub_io.py`, `state.py`, `agent_workflow.py`)**：默认单块恢复为 `1600` 日文字符（约 33 段上限、单场景最小 `260` 字 / `6` 段），滚动上下文收束至 5 段日汉双语 + 2 段后文预览，离场词表精简为仅已锁定/官方条目且上限 18 条，目标待译正文占比大幅提升，根治过度切碎场景导致的文学断气感。
- **文风门控零误伤与 Critic 护气策略 (`postprocess.py`, `pipeline.py`, `prompts.py`)**：从硬性文风告警中移除 `唯独 / 径直 / 犹疑 / 颇为 / 甚是 / 方才 / 不知为何 / 几分 / 些许 / 不由得 / 悄然 / 被要求` 等正常中文文学表达，放宽短段“的”字阈值，防止好译文被误送审校；Critic 改为“只修真病、护住文气、点到为止”（`temperature_critic: 0.28`，邻域 `neighbor_radius=3`），且词表强制检查只约束已锁定官方译名与角色名，避免未锁定 AI 猜词反覆覆盖自然文笔。
- **反剧透机制加固 (`state.py`)**：修复 `_href_visible_at` 在相对路径与文件名（如 `p-012.xhtml` vs `xhtml/p-012.xhtml`）混用时的默认放行漏洞，改为路径归一化匹配且未知章节默认 fail-closed，彻底阻断后章角色关系与伏笔提前泄漏到前章。

### 整本连贯、稳定性与全端同步（含 P0–P2 工程能力）
- **模型截断与残缺 JSON 弹性恢复 (`llm_client.py`, `pipeline.py`)**：强化截断响应检测、脏 JSON 容错修复与段落级定向补译，增强官方设定联网检索置信度护栏与异常隔离。
- **场景切换追踪与 Phase 1.5 全书叙事骨架 (`epub_io.py`, `state.py`, `pipeline.py`, `prompts.py`)**：自动识别空行/星号/分隔线场景切换并标记 `scene_break_before`；新增 Phase 1.5 全书词表归并与 `narrative_skeleton` 叙事骨架提炼，支持 `--parallel-chapters` 多章并行连贯模式、非正文页自动过滤以及打包前全书一致性审计。
- **智能体工具链补全 (`agent_workflow.py`, `mcp_server.py`, `translate_epub.py`, `SKILL.md`)**：新增 `scan_book_entities`（CLI `agent scan-entities`）全书实体预扫工具；`get_next_batch` 同步改为纯正向示范输出；三大 `SKILL.md` 与 `docs/AGENT_WORKFLOW.md` 全面对齐。
- **双端可执行产物同步发布 (`packaging/`, `.github/workflows/build-windows-exe.yml`)**：除桌面图形版 **`Sumiwataru.exe`** 外，新增独立控制台可执行文件 **`Sumiwataru-CLI.exe`**（内置直译、Agent 工作流与 Stdio MCP 服务，剔除 PyQt6 体积更轻），GitHub Release 一键发布 CLI 与 GUI 双端正式版。

---

## v2.1.0 (2026-12-08)

### 轻小说翻译质感全面升级
- **双限场景边界分块 (`epub_io.py`, `config.yaml`)**：默认采用字符上限 `1600` + 自动折算段落上限（~35 段/块）并在场景切换/小节标题/对话收束处优先切分，配合 8 段日汉双语滚动上下文，根治对话密集章单批 60–85 段导致的模型注意力衰减。
- **全书文体档案 (`style_profile`) 与角色别名声纹召回 (`state.py`, `prompts.py`)**：Phase 1 建档新增全书文体定调档案（题材空气感、主视角独白温度、对白节奏、人物互称规则、反复意象与双关）；角色条目新增 `aliases` 常见简称，词表与前章摘要召回自动支持别名、去空格及 3–4 字日语姓名拆分匹配。
- **正反对比示范与去冗余提示词 (`config.yaml`, `config.py`, `prompts.py`)**：重写全部 4 套文风预设（`lucid_grace` / `crisp_modern` / `literary_cinematic` / `snappy_banter`），内置 21 组「日文 / 避坑死译 / 活译质感」正反对比范例；精简各阶段重复禁令并赋予 Critic 整句重顺权限。
- **`turbo` 模式模型路由修复 (`pipeline.py`)**：默认 `turbo` 融合精译改用高质量 `models["polish"]`（未配置时回退 `draft`），同步调优 `temperature_polish` (`0.45`) 与 `temperature_critic` (`0.22`)。

### 质检、文风门控与官方设定考据
- **日汉假朋友硬检与零误报边界保护 (`postprocess.py`)**：`check_paragraph_qa` 新增日汉假朋友检测（`お湯→汤水`、`床(ゆか)→睡床`、`手紙→手纸`、`勉強→勉强`、`汽車→汽车`、`階段→阶段`、`大丈夫→大丈夫`）；为词表检查增加假名边界保护（避免 `アキ` 误撞 `アキレス腱`），并豁免纯汉字短标题/署期。
- **七类轻小说文风诊断与质量门控 (`postprocess.py`)**：扩展 `collect_style_hints` 与 `needs_critic_review`，覆盖日式因果倒装（`，是因为……`）、`我是……的` 解释壳、`睁开眼皮`、`不知为何`、死板舞台腔/老气书面词、短段密集“的”字链等病灶，并豁免原文蓄意人称排比。
- **官方设定联网准确性提升 (`lore_search.py`)**：中文维基查询统一带 `variant=zh-cn` 自动转简体并扩大正文扫描窗口至 `18,000` 字；支持卷号后缀剥离与姓名空格容忍匹配；新增 Bangumi 动画条目 (`type=2`) 角色回退与无 LLM 置信度护栏（`>= 0.72`），隔离维基步骤异常防止丢失已有候选。

### 整本连贯性、断点恢复与全端一致
- **跨章连贯与原子断点恢复 (`state.py`, `pipeline.py`, `agent_workflow.py`)**：加入 `source.json` 原书指纹校验、跨进程 `filelock` 写锁、段落级残缺响应定向补译、上一章末尾双语衔接与人物/物件重现时的早期摘要召回，支持 `--allow-partial` 试读本导出。
- **CLI / MCP / GUI / SKILL 同步升级**：
  - `translate_epub.py` 新增 `-V`/`--version`、`--no-chapter-summary`、`--chunk-max-chars`，`agent` 子命令补齐 `--chunk-max-paragraphs` 与 `--style-profile-json`。
  - MCP `init_book` / `update_glossary` 同步支持 `chunk_max_paragraphs` 与 `style_profile`，小词表（`<= 80` 条）自适应全量注入。
  - GUI 工作台新增 Critic 终审策略下拉与「启用跨章摘要衔接」开关；双语校对页新增「文风瑕疵 (`style_hint`)」筛选与合并提示。
  - PyInstaller 打包配置 (`packaging/sumiwataru.spec`) 显式纳入 `filelock` 隐藏依赖，构建脚本打印当前版本号。

---

## v1.0.1 (2026-12-03)

- 规范仓库 `.gitattributes` 行尾配置（源码/文档 LF，PowerShell 脚本 CRLF）并修复 Windows CI 下 `SKILL.md` 换行符比对测试。
- 统一版本同步至 `1.0.1` 并自动发布 Windows 单文件版 `Sumiwataru.exe`。

---

## v1.0.0 (2026-12-03)

- 首次发布 **澄渡 · Sumiwataru**：双形态架构（PyQt6 桌面端 EXE + 零 API Key 订阅智能体 MCP/CLI/SKILL 工作流）。
- 内置 13 项主流大模型服务商预设、5 阶段分层配模、官方设定优先联网检索（Bangumi / Wikipedia / 萌娘百科 / Bing / DDG）、三大流水线模式（`turbo` / `precision` / `fast`）以及竖排日版 EPUB 转横排简体中文无损打包。
