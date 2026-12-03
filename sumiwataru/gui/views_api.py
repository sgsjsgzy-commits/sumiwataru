from __future__ import annotations

from dataclasses import replace
import re
import uuid
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from sumiwataru.config import (
    PROVIDER_PRESETS,
    UserProfile,
    get_provider_preset,
    list_provider_presets,
    load_profiles,
    profile_from_env,
    save_profiles,
)
from sumiwataru.gui import (
    CardFrame,
    PillBadge,
    WorkerContext,
    WorkerThread,
    make_section_header,
)
from sumiwataru.llm_client import LLMClient


MODEL_ROLES: list[tuple[str, str, str]] = [
    ("extract", "抽词与未知设定识别 (Extract)", "建议低成本高速模型，如 deepseek-chat / gemini-2.5-flash"),
    ("draft", "初译 / 极速精译主力 (Draft / Turbo)", "承担整本主翻译或 Turbo 融合精译"),
    ("polish", "清澄润色模型 (Polish)", "三阶精译专用文学打磨，追求中文灵气与节奏"),
    ("critic", "审校校准模型 (Critic)", "核查错漏译、人称漂移与质量门控可疑段落"),
    ("lore", "联网设定消歧 (Lore Verify)", "从 Bangumi/Wiki 候选摘要中锁定官方中文译名"),
]


class ApiSettingsView(QWidget):
    """Personal API Vault, 13 Provider Presets, Tiered Model Routing, and Live Connection Tester."""

    profile_changed = pyqtSignal(object)  # emits UserProfile
    log_message = pyqtSignal(str, str)  # level, msg

    def __init__(self, config: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = "light"
        self._profiles: list[UserProfile] = []
        self._current_index: int = 0
        self._loading_ui = False
        self._test_worker: WorkerThread | None = None
        self._preset_buttons: dict[str, QPushButton] = {}
        self._model_combos: dict[str, QComboBox] = {}

        self._build_ui()
        self._load_initial_profiles()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(20, 18, 20, 22)
        root.setSpacing(14)

        # Page title
        title_row = QHBoxLayout()
        title_lbl = QLabel("API 与分层模型配置")
        title_lbl.setProperty("role", "title")
        subtitle_lbl = QLabel("支持 13 家主流大模型与本地推理端点，界面遮罩保护密钥显示，并原子存储在本地 profiles.json")
        subtitle_lbl.setProperty("role", "muted")
        subtitle_lbl.setWordWrap(True)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title_col.addWidget(title_lbl)
        title_col.addWidget(subtitle_lbl)
        title_row.addLayout(title_col, 1)
        root.addLayout(title_row)

        # 1. Profile Vault Bar
        vault_card = CardFrame()
        vault_layout = QVBoxLayout(vault_card)
        vault_layout.setContentsMargins(16, 14, 16, 14)
        vault_layout.setSpacing(10)
        vault_layout.addWidget(make_section_header("多配置档案库 (Profile Vault)", "快速切换不同平台或书目专用密钥"))

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumHeight(34)
        self.profile_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.profile_combo.setMinimumContentsLength(14)
        self.profile_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_selected)
        bar.addWidget(self.profile_combo, 2)

        self.btn_new_profile = QPushButton("新建")
        self.btn_new_profile.clicked.connect(self._on_new_profile)
        self.btn_save_profile = QPushButton("保存配置")
        self.btn_save_profile.setProperty("variant", "primary")
        self.btn_save_profile.clicked.connect(self._on_save_profile)
        self.btn_save_as = QPushButton("另存为")
        self.btn_save_as.clicked.connect(self._on_save_as_profile)
        self.btn_delete_profile = QPushButton("删除")
        self.btn_delete_profile.setProperty("variant", "danger")
        self.btn_delete_profile.clicked.connect(self._on_delete_profile)

        for btn in (
            self.btn_new_profile,
            self.btn_save_profile,
            self.btn_save_as,
            self.btn_delete_profile,
        ):
            btn.setMinimumHeight(34)
            bar.addWidget(btn)
        vault_layout.addLayout(bar)
        root.addWidget(vault_card)

        # 2. One-click Provider Presets (13 built-in)
        preset_card = CardFrame()
        preset_layout = QVBoxLayout(preset_card)
        preset_layout.setContentsMargins(16, 14, 16, 14)
        preset_layout.setSpacing(10)
        preset_layout.addWidget(
            make_section_header("一键服务商预设 (13 家内置)", "点击即可自动填充 Base URL、协议与推荐模型")
        )

        self._preset_group = QButtonGroup(self)
        self._preset_group.setExclusive(True)
        grid = QGridLayout()
        grid.setSpacing(8)
        presets = list_provider_presets()
        short_labels = {
            "gemini": "Google Gemini",
            "siliconflow": "硅基流动 SiliconFlow",
            "volcengine": "火山方舟 Ark",
            "bailian": "阿里百炼 Qwen",
            "vllm": "vLLM / SakuraLLM",
        }
        cols = 4
        for idx, preset in enumerate(presets):
            pid = preset["id"]
            btn = QPushButton(short_labels.get(pid, preset["name"]))
            btn.setCheckable(True)
            btn.setProperty("chip", "true")
            btn.setMinimumHeight(32)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setToolTip(f"{preset['name']} — {preset.get('description', '')}")
            btn.clicked.connect(lambda checked, p_id=pid: self._apply_provider_preset(p_id))
            self._preset_group.addButton(btn)
            self._preset_buttons[pid] = btn
            grid.addWidget(btn, idx // cols, idx % cols)
        preset_layout.addLayout(grid)

        self.provider_hint_label = QLabel("")
        self.provider_hint_label.setProperty("role", "muted")
        self.provider_hint_label.setWordWrap(True)
        preset_layout.addWidget(self.provider_hint_label)
        root.addWidget(preset_card)

        # 3. Credentials & Transport Card
        conn_card = CardFrame()
        conn_layout = QVBoxLayout(conn_card)
        conn_layout.setContentsMargins(16, 14, 16, 14)
        conn_layout.setSpacing(10)
        conn_layout.addWidget(make_section_header("接口连接与传输参数"))

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：DeepSeek 日翻主力")
        self.name_edit.setMinimumHeight(32)
        form.addRow("配置档案名称:", self.name_edit)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("sk-...（本地 Ollama/vLLM 可留空）")
        self.api_key_edit.setMinimumHeight(32)
        self.btn_toggle_key = QPushButton("显示")
        self.btn_toggle_key.setCheckable(True)
        self.btn_toggle_key.setMinimumHeight(32)
        self.btn_toggle_key.setMinimumWidth(70)
        self.btn_toggle_key.toggled.connect(self._on_toggle_key_visibility)
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.btn_toggle_key)
        form.addRow("API Key:", key_row)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://api.deepseek.com/v1")
        self.base_url_edit.setMinimumHeight(32)
        self.protocol_combo = QComboBox()
        self.protocol_combo.addItem("OpenAI 兼容", "openai")
        self.protocol_combo.addItem("Anthropic 原生", "anthropic")
        self.protocol_combo.setMinimumHeight(32)
        self.protocol_combo.setMinimumWidth(145)
        url_row.addWidget(self.base_url_edit, 1)
        url_row.addWidget(self.protocol_combo)
        form.addRow("Base URL / 协议:", url_row)

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("可选 HTTP/HTTPS 代理，如 http://127.0.0.1:7890")
        self.proxy_edit.setMinimumHeight(32)
        form.addRow("HTTP 代理:", self.proxy_edit)

        limits_row = QHBoxLayout()
        limits_row.setSpacing(12)
        self.rps_spin = QDoubleSpinBox()
        self.rps_spin.setRange(0.0, 100.0)
        self.rps_spin.setSingleStep(0.5)
        self.rps_spin.setDecimals(1)
        self.rps_spin.setSpecialValueText("不限流 (0)")
        self.rps_spin.setSuffix(" req/s")
        self.rps_spin.setMinimumHeight(32)
        self.rps_spin.setMinimumWidth(140)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 600)
        self.timeout_spin.setValue(90)
        self.timeout_spin.setSuffix(" 秒")
        self.timeout_spin.setMinimumHeight(32)
        self.timeout_spin.setMinimumWidth(110)

        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)
        self.retries_spin.setValue(int(self._config.get("pipeline", {}).get("max_retries", 3)))
        self.retries_spin.setSuffix(" 次")
        self.retries_spin.setMinimumHeight(32)
        self.retries_spin.setMinimumWidth(100)

        limits_row.addWidget(QLabel("RPS 限流:"))
        limits_row.addWidget(self.rps_spin)
        limits_row.addWidget(QLabel("请求超时:"))
        limits_row.addWidget(self.timeout_spin)
        limits_row.addWidget(QLabel("失败重试:"))
        limits_row.addWidget(self.retries_spin)
        limits_row.addStretch(1)
        form.addRow("并发保护:", limits_row)

        conn_layout.addLayout(form)
        root.addWidget(conn_card)

        # 4. Tiered Model Routing & Connection Test Card
        model_card = CardFrame()
        model_layout = QVBoxLayout(model_card)
        model_layout.setContentsMargins(16, 14, 16, 14)
        model_layout.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.addWidget(
            make_section_header("分层模型路由 (Tiered Model Routing)", "各阶段可自由混搭快模型与精译模型，也可直接输入模型名")
        )
        self.btn_sync_models = QPushButton("将主模型同步到全部阶段")
        self.btn_sync_models.setMinimumHeight(30)
        self.btn_sync_models.clicked.connect(self._on_sync_draft_to_all)
        header_row.addWidget(self.btn_sync_models)
        model_layout.addLayout(header_row)

        model_form = QFormLayout()
        model_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        model_form.setHorizontalSpacing(14)
        model_form.setVerticalSpacing(9)

        for role_key, role_label, role_tip in MODEL_ROLES:
            combo = QComboBox()
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(14)
            combo.setMinimumHeight(32)
            combo.setMinimumWidth(200)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.setToolTip(role_tip)
            self._model_combos[role_key] = combo
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(10)
            row_l.addWidget(combo, 2)
            tip_lbl = QLabel(role_tip)
            tip_lbl.setProperty("role", "muted")
            tip_lbl.setWordWrap(True)
            row_l.addWidget(tip_lbl, 3)
            model_form.addRow(f"{role_label}:", row_w)

        model_layout.addLayout(model_form)

        # Test Connection Row
        test_row = QHBoxLayout()
        test_row.setSpacing(12)
        self.btn_test_conn = QPushButton("一键测试连接并拉取模型列表")
        self.btn_test_conn.setProperty("variant", "primary")
        self.btn_test_conn.setMinimumHeight(36)
        self.btn_test_conn.clicked.connect(self._on_test_connection)

        self.test_badge = PillBadge("未测试", "neutral")
        self.test_badge.setMinimumHeight(26)

        self.test_detail_label = QLabel("点击右侧按钮将校验密钥、测试延迟并自动填充可用模型下拉列表")
        self.test_detail_label.setProperty("role", "muted")
        self.test_detail_label.setWordWrap(True)

        test_row.addWidget(self.btn_test_conn)
        test_row.addWidget(self.test_badge)
        test_row.addWidget(self.test_detail_label, 1)
        model_layout.addLayout(test_row)

        root.addWidget(model_card)
        root.addStretch(1)

    # ------------------------------------------------------------------
    # Profile Management
    # ------------------------------------------------------------------

    def _load_initial_profiles(self) -> None:
        loaded: list[UserProfile] = []
        try:
            loaded = load_profiles()
        except Exception as exc:  # noqa: BLE001
            self.log_message.emit("warning", f"读取 profiles.json 失败，将使用环境回退配置: {exc}")

        if not loaded:
            env_prof = profile_from_env()
            if env_prof.api_key:
                loaded = [env_prof]
            else:
                preset = get_provider_preset("deepseek")
                loaded = [
                    UserProfile(
                        id="default",
                        name="DeepSeek 默认",
                        provider="deepseek",
                        protocol=preset["protocol"],
                        api_key="",
                        base_url=preset["base_url"],
                        models={
                            k: preset["default_model"]
                            for k in ("extract", "draft", "polish", "critic", "lore")
                        },
                        active=True,
                    )
                ]

        self._profiles = loaded
        active_idx = 0
        for i, prof in enumerate(self._profiles):
            if prof.active:
                active_idx = i
                break
        self._refresh_profile_combo(active_idx)
        self._load_profile_into_form(self._profiles[active_idx])

    def _refresh_profile_combo(self, select_index: int = 0) -> None:
        self._loading_ui = True
        try:
            self.profile_combo.clear()
            for prof in self._profiles:
                prefix = "★ " if prof.active else ""
                self.profile_combo.addItem(f"{prefix}{prof.name}  [{prof.provider}]", prof.id)
            if self._profiles:
                idx = max(0, min(select_index, len(self._profiles) - 1))
                self.profile_combo.setCurrentIndex(idx)
                self._current_index = idx
        finally:
            self._loading_ui = False

    def _populate_model_options(self, models: list[str], selected: dict[str, str] | None = None) -> None:
        selected = selected or {}
        for role_key, combo in self._model_combos.items():
            current_text = selected.get(role_key) or combo.currentText().strip()
            combo.blockSignals(True)
            combo.clear()
            items: list[str] = []
            for m in models:
                if m and m not in items:
                    items.append(m)
            if current_text and current_text not in items:
                items.insert(0, current_text)
            combo.addItems(items)
            if current_text:
                combo.setCurrentText(current_text)
            combo.blockSignals(False)

    def _load_profile_into_form(self, prof: UserProfile) -> None:
        self._loading_ui = True
        try:
            self.name_edit.setText(prof.name)
            self.api_key_edit.setText(prof.api_key)
            self.base_url_edit.setText(prof.base_url)
            proto_idx = self.protocol_combo.findData(prof.protocol)
            self.protocol_combo.setCurrentIndex(max(0, proto_idx))
            self.proxy_edit.setText(prof.proxy)
            self.rps_spin.setValue(float(prof.rps_limit))
            self.timeout_spin.setValue(int(round(prof.timeout_sec or 90)))

            preset = get_provider_preset(prof.provider)
            pid = preset["id"]
            if pid in self._preset_buttons:
                self._preset_buttons[pid].setChecked(True)
            self._update_provider_hint(preset)
            self._populate_model_options(list(preset.get("models") or []), prof.models)
        finally:
            self._loading_ui = False

    def _update_provider_hint(self, preset: dict[str, Any]) -> None:
        desc = preset.get("description", "")
        key_note = "需要 API Key" if preset.get("requires_key", True) else "本地端点通常无需真实 API Key"
        self.provider_hint_label.setText(f"当前服务商：{preset.get('name')} — {desc}（{key_note}）")

    def _selected_provider_id(self) -> str:
        for pid, btn in self._preset_buttons.items():
            if btn.isChecked():
                return pid
        return "custom"

    def _read_form_into_profile(self, base: UserProfile | None = None) -> UserProfile:
        prof_id = base.id if base else uuid.uuid4().hex[:8]
        models = {
            role: self._model_combos[role].currentText().strip()
            for role in ("extract", "draft", "polish", "critic", "lore")
        }
        draft_fallback = models["draft"] or "deepseek-chat"
        for role in ("extract", "draft", "polish", "critic", "lore"):
            if not models[role]:
                models[role] = draft_fallback

        return UserProfile(
            id=prof_id,
            name=self.name_edit.text().strip() or "未命名配置",
            provider=self._selected_provider_id(),
            protocol=str(self.protocol_combo.currentData() or "openai"),
            api_key=self.api_key_edit.text().strip(),
            base_url=self.base_url_edit.text().strip(),
            proxy=self.proxy_edit.text().strip(),
            timeout_sec=float(self.timeout_spin.value()),
            rps_limit=float(self.rps_spin.value()),
            models=models,
            active=base.active if base else True,
        )

    def _apply_provider_preset(self, provider_id: str) -> None:
        if self._loading_ui:
            return
        preset = get_provider_preset(provider_id)
        self._update_provider_hint(preset)
        if preset.get("base_url"):
            self.base_url_edit.setText(preset["base_url"])
        proto_idx = self.protocol_combo.findData(preset.get("protocol", "openai"))
        self.protocol_combo.setCurrentIndex(max(0, proto_idx))
        default_model = preset.get("default_model") or ""
        preset_models = list(preset.get("models") or [])
        selected = {role: default_model for role in ("extract", "draft", "polish", "critic", "lore")}
        self._populate_model_options(preset_models, selected)
        current_name = self.name_edit.text().strip()
        if not current_name or any(current_name.startswith(p["name"].split(" ")[0]) for p in PROVIDER_PRESETS.values()):
            self.name_edit.setText(preset["name"])

    def _on_profile_selected(self, index: int) -> None:
        if self._loading_ui or index < 0 or index >= len(self._profiles):
            return
        self._current_index = index
        for i, p in enumerate(self._profiles):
            p.active = i == index
        self._load_profile_into_form(self._profiles[index])
        self._persist_profiles(emit=True)

    def _on_new_profile(self) -> None:
        preset = get_provider_preset("deepseek")
        new_prof = UserProfile(
            id=uuid.uuid4().hex[:8],
            name=f"新配置 {len(self._profiles) + 1}",
            provider="deepseek",
            protocol=preset["protocol"],
            api_key="",
            base_url=preset["base_url"],
            models={k: preset["default_model"] for k in ("extract", "draft", "polish", "critic", "lore")},
            active=True,
        )
        for p in self._profiles:
            p.active = False
        self._profiles.append(new_prof)
        new_idx = len(self._profiles) - 1
        self._refresh_profile_combo(new_idx)
        self._load_profile_into_form(new_prof)
        self._persist_profiles(emit=True)

    def _on_save_profile(self) -> None:
        if not self._profiles:
            self._profiles.append(UserProfile(id="default", active=True))
            self._current_index = 0
        updated = self._read_form_into_profile(self._profiles[self._current_index])
        updated.active = True
        for i, p in enumerate(self._profiles):
            p.active = i == self._current_index
        self._profiles[self._current_index] = updated
        self._config.setdefault("pipeline", {})["max_retries"] = int(self.retries_spin.value())
        self._refresh_profile_combo(self._current_index)
        self._persist_profiles(emit=True)
        self.test_detail_label.setText(f"已保存配置档案「{updated.name}」到本地 Vault")

    def _on_save_as_profile(self) -> None:
        suggested = f"{self.name_edit.text().strip() or '自定义'} 副本"
        name, ok = QInputDialog.getText(self, "另存为新配置", "请输入新配置名称:", text=suggested)
        if not ok or not name.strip():
            return
        new_prof = self._read_form_into_profile(None)
        new_prof = replace(new_prof, id=uuid.uuid4().hex[:8], name=name.strip(), active=True)
        for p in self._profiles:
            p.active = False
        self._profiles.append(new_prof)
        new_idx = len(self._profiles) - 1
        self._refresh_profile_combo(new_idx)
        self._load_profile_into_form(new_prof)
        self._persist_profiles(emit=True)

    def _on_delete_profile(self) -> None:
        if len(self._profiles) <= 1:
            QMessageBox.information(self, "提示", "至少保留一个配置档案，可直接修改当前配置内容。")
            return
        victim = self._profiles[self._current_index]
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除配置档案「{victim.name}」吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._profiles.pop(self._current_index)
        new_idx = max(0, min(self._current_index, len(self._profiles) - 1))
        self._profiles[new_idx].active = True
        self._refresh_profile_combo(new_idx)
        self._load_profile_into_form(self._profiles[new_idx])
        self._persist_profiles(emit=True)

    def _persist_profiles(self, emit: bool = False) -> None:
        try:
            save_profiles(self._profiles)
        except Exception as exc:  # noqa: BLE001
            self.log_message.emit("warning", f"保存 profiles.json 失败: {exc}")
        if emit and self._profiles:
            self.profile_changed.emit(self.get_current_profile())

    def _on_toggle_key_visibility(self, checked: bool) -> None:
        if checked:
            self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_toggle_key.setText("隐藏")
        else:
            self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_toggle_key.setText("显示")

    def _on_sync_draft_to_all(self) -> None:
        draft_model = self._model_combos["draft"].currentText().strip()
        if not draft_model:
            return
        for role_key, combo in self._model_combos.items():
            if role_key != "draft":
                combo.setCurrentText(draft_model)
        self.test_detail_label.setText(f"已将主模型 {draft_model} 同步到所有 5 个阶段")

    # ------------------------------------------------------------------
    # Live Connection Test + Remote Model Listing (QThread)
    # ------------------------------------------------------------------

    def _on_test_connection(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        prof = self.get_current_profile()
        retries = int(self.retries_spin.value())

        self.btn_test_conn.setEnabled(False)
        self.test_badge.setText("连接测试中...")
        self.test_badge.apply_tone("info", self._theme)
        self.test_detail_label.setText(f"正在连接 {prof.base_url} 并拉取可用模型列表...")

        def task(_ctx: WorkerContext) -> dict[str, Any]:
            client = LLMClient(
                api_key=prof.api_key,
                base_url=prof.base_url,
                protocol=prof.protocol,
                max_retries=retries,
                timeout=min(float(prof.timeout_sec or 30.0), 25.0),
                proxy=prof.proxy,
                rps=prof.rps_limit,
            )
            try:
                models: list[str] = []
                list_err = ""
                try:
                    models = client.list_models(timeout=12.0)
                except Exception as exc:  # noqa: BLE001
                    list_err = str(exc)

                probe_model = prof.models.get("draft", "").strip() or (models[0] if models else "")
                ok, latency_ms, msg = client.test_connection(model=probe_model or None)
                return {
                    "ok": ok,
                    "latency_ms": latency_ms,
                    "message": msg,
                    "models": models,
                    "list_err": list_err,
                }
            finally:
                client.close()

        worker = WorkerThread(task, self)
        worker.finished_result.connect(self._on_test_finished)
        worker.failed.connect(self._on_test_failed)
        self._test_worker = worker
        worker.start()

    def _on_test_finished(self, result: dict[str, Any]) -> None:
        self.btn_test_conn.setEnabled(True)
        ok = bool(result.get("ok"))
        latency_ms = float(result.get("latency_ms") or 0.0)
        models: list[str] = list(result.get("models") or [])
        msg = str(result.get("message") or "")
        list_err = str(result.get("list_err") or "")

        if models:
            cur_selected = {k: c.currentText().strip() for k, c in self._model_combos.items()}
            self._populate_model_options(models, cur_selected)

        if ok:
            self.test_badge.setText(f"可用 · {latency_ms:.0f} ms")
            self.test_badge.apply_tone("success", self._theme)
            extra = f"；拉取到 {len(models)} 个模型" if models else (f"（模型列表未开放：{list_err[:60]}）" if list_err else "")
            self.test_detail_label.setText(f"{msg}{extra}")
            self.log_message.emit("info", f"API 测试成功 ({latency_ms:.0f} ms): {msg}")
        else:
            self.test_badge.setText(f"失败 · {latency_ms:.0f} ms")
            self.test_badge.apply_tone("danger", self._theme)
            self.test_detail_label.setText(f"连接异常：{msg}")
            self.log_message.emit("error", f"API 测试失败: {msg}")

    def _on_test_failed(self, err: str) -> None:
        self.btn_test_conn.setEnabled(True)
        self.test_badge.setText("异常")
        self.test_badge.apply_tone("danger", self._theme)
        self.test_detail_label.setText(f"测试异常：{err}")
        self.log_message.emit("error", f"API 测试异常: {err}")

    # ------------------------------------------------------------------
    # Public Accessors for Studio / Glossary / MainWindow
    # ------------------------------------------------------------------

    def get_current_profile(self) -> UserProfile:
        base = self._profiles[self._current_index] if self._profiles else None
        return self._read_form_into_profile(base)

    def get_models_map(self) -> dict[str, str]:
        return self.get_current_profile().models

    def create_llm_client(self) -> LLMClient:
        prof = self.get_current_profile()
        return LLMClient(
            api_key=prof.api_key,
            base_url=prof.base_url,
            protocol=prof.protocol,
            max_retries=int(self.retries_spin.value()),
            timeout=float(prof.timeout_sec or 90.0),
            proxy=prof.proxy,
            rps=float(prof.rps_limit or 0.0),
        )

    def apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        tone = "neutral"
        txt = self.test_badge.text()
        if "可用" in txt:
            tone = "success"
        elif "失败" in txt or "异常" in txt:
            tone = "danger"
        elif "测试中" in txt:
            tone = "info"
        self.test_badge.apply_tone(tone, theme_name)
