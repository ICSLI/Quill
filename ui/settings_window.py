"""
설정 창

API 설정, 단축키 설정 등을 관리합니다.
"""

import json
import logging
from copy import deepcopy
from urllib.parse import urlsplit
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QGroupBox, QFormLayout,
    QMessageBox, QTabWidget, QWidget, QComboBox,
    QPlainTextEdit, QCheckBox, QSpinBox, QDoubleSpinBox
)
from PySide6.QtCore import Signal, Qt

from ui.styles import apply_dark_theme
from core.ai_provider import (
    DEFAULT_TIMEOUT, MAX_TIMEOUT, MIN_TIMEOUT,
    RESERVED_PARAMS, validate_api_key, validate_api_url, validate_timeout,
)
from app.hotkey_manager import validate_hotkeys


logger = logging.getLogger(__name__)


def _api_origin(url):
    parsed = urlsplit(validate_api_url(url))
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, parsed.hostname, port


class HotkeyEdit(QLineEdit):
    """단축키 입력 위젯 - 직접 텍스트 입력"""

    SPECIAL_KEYS = {
        'space', 'enter', 'tab', 'esc', 'backspace', 'delete',
        'insert', 'home', 'end', 'page_up', 'page_down',
        'up', 'down', 'left', 'right',
        *(f'f{n}' for n in range(1, 25)),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setPlaceholderText("e.g., <ctrl>+<space>, <ctrl>+<shift>+a, <alt>+q")

    def get_key_sequence(self) -> str:
        """현재 키 시퀀스 반환 (정규화된 형식)"""
        user_input = self.text().strip()
        if not user_input:
            return ""

        parts = user_input.split('+')
        converted_parts = []

        for part in parts:
            part = part.strip()
            if part.startswith('<') and part.endswith('>'):
                key_name = part[1:-1].lower()
                if key_name in ('ctrl', 'shift', 'alt', 'cmd') or key_name in self.SPECIAL_KEYS or key_name.isdigit():
                    converted_parts.append(f'<{key_name}>')
                else:
                    converted_parts.append(key_name)
            else:
                converted_parts.append(part.lower())

        return '+'.join(converted_parts)

    def set_key_sequence(self, sequence: str):
        self.setText(sequence)


class SettingsWindow(QDialog):
    """설정 창"""

    settings_saved = Signal(dict)

    def __init__(self, config_manager, prompt_manager=None, parent=None, *, hotkey_manager=None):
        super().__init__(parent)

        self.config_manager = config_manager
        self.prompt_manager = prompt_manager
        self.hotkey_manager = hotkey_manager
        self._prompt_drafts = deepcopy(prompt_manager.prompts) if prompt_manager else {}
        self._current_prompt_key = None
        self._reset_prompt_keys = set()

        self.setWindowTitle("Quill - Settings")
        self.setModal(True)
        self.setMinimumWidth(600)
        self.setMinimumHeight(420)

        self._setup_ui()
        self._load_current_settings()
        apply_dark_theme(self)

        logger.debug("SettingsWindow initialized")

    def _setup_ui(self):
        """UI 구성"""
        layout = QVBoxLayout()
        layout.setSpacing(16)
        layout.setContentsMargins(16, 16, 16, 16)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._create_api_tab(), "API")
        self.tabs.addTab(self._create_hotkey_tab(), "Hotkey")
        if self.prompt_manager:
            self.tabs.addTab(self._create_prompts_tab(), "Prompts")

        layout.addWidget(self.tabs)

        button_layout = QHBoxLayout()
        button_layout.addStretch()

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        button_layout.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Save")
        self.btn_save.setObjectName("sendButton")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._on_save)
        button_layout.addWidget(self.btn_save)

        layout.addLayout(button_layout)
        self.setLayout(layout)

    def _create_api_tab(self):
        """API 설정 탭 생성"""
        tab = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(16)

        api_group = QGroupBox("API Configuration")
        api_layout = QFormLayout()
        api_layout.setSpacing(12)

        self.input_base_url = QLineEdit()
        self.input_base_url.setPlaceholderText("e.g., http://localhost:8080/v1")
        api_layout.addRow("Base URL:", self.input_base_url)

        self.input_api_key = QLineEdit()
        self.input_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_api_key.setPlaceholderText("Optional (leave empty to keep current)")
        api_layout.addRow("API Key:", self.input_api_key)

        self.clear_api_key = QCheckBox("Remove saved API key")
        self.clear_api_key.toggled.connect(self.input_api_key.setDisabled)
        api_layout.addRow("", self.clear_api_key)

        self.input_model = QLineEdit()
        self.input_model.setPlaceholderText("e.g., gemma-3-12b-it")
        api_layout.addRow("Model:", self.input_model)

        self.input_timeout = QSpinBox()
        self.input_timeout.setRange(int(MIN_TIMEOUT), int(MAX_TIMEOUT))
        self.input_timeout.setSingleStep(5)
        self.input_timeout.setSuffix(" s")
        self.input_timeout.setValue(int(DEFAULT_TIMEOUT))
        api_layout.addRow("Timeout:", self.input_timeout)

        self.input_additional_params = QPlainTextEdit()
        self.input_additional_params.setPlaceholderText(
            'Optional JSON format:\n'
            '{\n'
            '  "reasoning_effort": "high",\n'
            '  "top_p": 0.9\n'
            '}'
        )
        self.input_additional_params.setMaximumHeight(120)
        api_layout.addRow("Additional Params:", self.input_additional_params)

        params_help = QLabel(
            'Optional API parameters. Set "temperature": null for models that reject temperature.'
        )
        params_help.setObjectName("subtitleLabel")
        params_help.setWordWrap(True)
        api_layout.addRow("", params_help)

        api_group.setLayout(api_layout)
        layout.addWidget(api_group)
        layout.addStretch()

        tab.setLayout(layout)
        return tab

    def _create_hotkey_tab(self):
        """핫키 설정 탭 생성"""
        tab = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(16)

        hotkey_group = QGroupBox("Global Hotkey")
        hotkey_layout = QFormLayout()
        hotkey_layout.setSpacing(12)

        self.input_hotkey = HotkeyEdit()
        hotkey_layout.addRow("Main Hotkey:", self.input_hotkey)

        self.input_quick_hotkey = HotkeyEdit()
        hotkey_layout.addRow("Quick Repeat:", self.input_quick_hotkey)

        help_label = QLabel(
            "Main Hotkey: Opens the prompt selection popup\n"
            "Quick Repeat: Repeats last action without popup (leave empty to disable)\n\n"
            "Format: <ctrl>+<space>, <ctrl>+<alt>+<space>, <alt>+q\n"
            "Note: Regular keys (a-z, 0-9) don't need angle brackets\n\n"
            "Choose combinations not used by other apps.\n"
            "While Quill is paused, saved shortcuts take effect when you select Resume."
        )
        help_label.setObjectName("subtitleLabel")
        help_label.setWordWrap(True)
        hotkey_layout.addRow("", help_label)

        hotkey_group.setLayout(hotkey_layout)
        layout.addWidget(hotkey_group)
        layout.addStretch()

        tab.setLayout(layout)
        return tab

    def _create_prompts_tab(self):
        """프롬프트 설정 탭 생성"""
        tab = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(16)

        if self.prompt_manager.has_unreadable_overrides:
            recovery = QLabel("Some saved prompts could not be loaded. Quill will keep a copy of the original "
                              "prompt file in the data folder if you save prompt changes.")
            recovery.setWordWrap(True)
            layout.addWidget(recovery)

        prompts_group = QGroupBox("Prompt Settings")
        prompts_layout = QFormLayout()
        prompts_layout.setSpacing(12)

        self.prompt_combo = QComboBox()
        self.prompt_combo.currentIndexChanged.connect(self._on_prompt_selected)
        prompts_layout.addRow("Select Prompt:", self.prompt_combo)

        self.prompt_name_edit = QLineEdit()
        self.prompt_name_edit.setPlaceholderText("Prompt name...")
        prompts_layout.addRow("Name:", self.prompt_name_edit)

        self.prompt_temp_edit = QDoubleSpinBox()
        self.prompt_temp_edit.setRange(0.0, 2.0)
        self.prompt_temp_edit.setSingleStep(0.1)
        self.prompt_temp_edit.setDecimals(2)
        prompts_layout.addRow("Temperature:", self.prompt_temp_edit)

        self.prompt_template_edit = QPlainTextEdit()
        self.prompt_template_edit.setMinimumHeight(150)
        prompts_layout.addRow("Template:", self.prompt_template_edit)

        prompts_group.setLayout(prompts_layout)
        layout.addWidget(prompts_group)

        help_label = QLabel(
            "Use {{text}} and {{instruction}} as variables.\n"
            "Changes are saved when you click Save. Cancel discards them.\n"
            "Custom prompt name cannot be changed."
        )
        help_label.setObjectName("subtitleLabel")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)

        prompt_btn_layout = QHBoxLayout()
        self.btn_reset_prompt = QPushButton("Reset to Default")
        self.btn_reset_prompt.clicked.connect(self._on_reset_prompt)
        prompt_btn_layout.addWidget(self.btn_reset_prompt)
        prompt_btn_layout.addStretch()

        layout.addLayout(prompt_btn_layout)
        layout.addStretch()

        self._load_prompts()

        tab.setLayout(layout)
        return tab

    def _load_prompts(self):
        """프롬프트 목록 로드"""
        if not self.prompt_manager:
            return
        try:
            self.prompt_combo.clear()
            for key, prompt in self._prompt_drafts.items():
                self.prompt_combo.addItem(prompt.get("name", key), key)
        except Exception as e:
            logger.error("Error loading prompts: %s", e)

    def _on_prompt_selected(self, index):
        """Keep edits when changing prompts without touching live settings."""
        if index < 0 or not self.prompt_manager:
            return
        if self._current_prompt_key is not None and not self._save_current_prompt():
            self.prompt_combo.blockSignals(True)
            self.prompt_combo.setCurrentIndex(self.prompt_combo.findData(self._current_prompt_key))
            self.prompt_combo.blockSignals(False)
            return
        self._current_prompt_key = self.prompt_combo.itemData(index)
        prompt = self._prompt_drafts[self._current_prompt_key]
        self.prompt_name_edit.setText(prompt.get("name", ""))
        self.prompt_temp_edit.setValue(float(prompt.get("temperature", 0.7)))
        self.prompt_template_edit.setPlainText(prompt.get("template", ""))
        self.prompt_name_edit.setReadOnly(self._current_prompt_key == "custom")

    def _save_current_prompt(self) -> bool:
        """Validate and stage the visible prompt without writing user data."""
        prompt_key = self._current_prompt_key
        if not self.prompt_manager or prompt_key is None:
            return True
        try:
            name = self.prompt_name_edit.text().strip()
            template = self.prompt_template_edit.toPlainText()
            if not name:
                raise ValueError("Prompt name cannot be empty.")
            if not template.strip():
                raise ValueError("Template cannot be empty.")
            temperature = round(float(self.prompt_temp_edit.value()), 2)
            if not 0.0 <= temperature <= 2.0:
                raise ValueError("Temperature must be between 0.0 and 2.0.")
            if self.prompt_manager.parser.is_chatml(template):
                self.prompt_manager.parser.parse(template)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Prompt", str(exc))
            return False
        draft = self._prompt_drafts[prompt_key]
        if prompt_key != "custom":
            draft["name"] = name
        draft["template"] = template
        draft["temperature"] = temperature
        self.prompt_combo.setItemText(self.prompt_combo.findData(prompt_key), draft["name"])
        return True

    def _on_reset_prompt(self):
        """Reset to Default 버튼 클릭 시"""
        if not self.prompt_manager:
            return

        try:
            current_index = self.prompt_combo.currentIndex()
            if current_index < 0:
                return

            prompt_key = self.prompt_combo.itemData(current_index)
            if prompt_key not in self.prompt_manager.default_prompts:
                QMessageBox.warning(
                    self,
                    "Cannot Reset",
                    "This is a custom prompt without a default version."
                )
                return

            prompt_name = self.fontMetrics().elidedText(
                self.prompt_combo.currentText(), Qt.TextElideMode.ElideRight, 140
            )
            reply = QMessageBox.question(
                self,
                "Reset to Default",
                f"Reset '{prompt_name}' to default?\n\nThis will discard your unsaved changes until you click Save.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

            default_prompt = self.prompt_manager.default_prompts[prompt_key]
            self._prompt_drafts[prompt_key] = deepcopy(default_prompt)
            self._reset_prompt_keys.add(prompt_key)

            self.prompt_name_edit.setText(default_prompt.get("name", ""))
            self.prompt_temp_edit.setValue(float(default_prompt.get("temperature", 0.7)))
            self.prompt_template_edit.setPlainText(default_prompt.get("template", ""))
            self.prompt_combo.setItemText(current_index, default_prompt.get("name", prompt_key))
            logger.info("Prompt %s reset to default draft", prompt_key)

        except Exception as e:
            logger.error("Error resetting prompt: %s", e)
            QMessageBox.critical(self, "Error", f"Failed to reset prompt: {e}")

    def _load_current_settings(self):
        """현재 설정 로드"""
        try:
            self.input_base_url.setText(self.config_manager.get("api.base_url", ""))
            self.input_model.setText(self.config_manager.get("api.model", ""))

            raw_timeout = self.config_manager.get("api.timeout", DEFAULT_TIMEOUT)
            try:
                timeout_value = int(round(validate_timeout(raw_timeout)))
            except ValueError:
                timeout_value = int(DEFAULT_TIMEOUT)
            self.input_timeout.setValue(timeout_value)

            additional_params = self.config_manager.get("api.additional_params", {})
            if additional_params:
                self.input_additional_params.setPlainText(
                    json.dumps(additional_params, indent=2, ensure_ascii=False)
                )

            self.input_hotkey.set_key_sequence(self.config_manager.get("hotkey.key", "<ctrl>+<space>"))
            self.input_quick_hotkey.set_key_sequence(self.config_manager.get("hotkey.quick_key", ""))
            logger.debug("Current settings loaded")

        except Exception as e:
            logger.error("Error loading settings: %s", e)
            QMessageBox.warning(self, "Error", f"Failed to load settings: {e}")

    def _on_save(self):
        """Validate the entire form before changing any live settings."""
        try:
            base_url = validate_api_url(self.input_base_url.text().strip())
            api_key = self.input_api_key.text().strip()
            if not self.clear_api_key.isChecked():
                validate_api_key(api_key)
            if (self.config_manager.get("api.api_key_encrypted", "")
                    and not api_key and not self.clear_api_key.isChecked()):
                try:
                    previous_origin = _api_origin(self.config_manager.get("api.base_url", ""))
                except ValueError:
                    previous_origin = None
                if _api_origin(base_url) != previous_origin:
                    raise ValueError(
                        "The API server has changed. Enter an API key for the new server "
                        "or select Remove saved API key before saving."
                    )
            model = self.input_model.text().strip()
            if not model:
                raise ValueError("Please enter a Model name.")
            timeout = int(validate_timeout(self.input_timeout.value()))
            params_text = self.input_additional_params.toPlainText().strip()
            additional_params = json.loads(params_text) if params_text else {}
            if not isinstance(additional_params, dict):
                raise ValueError("Additional Parameters must be a JSON object.")
            reserved = RESERVED_PARAMS.intersection(additional_params)
            if reserved:
                raise ValueError("Additional Parameters cannot override: " + ", ".join(sorted(reserved)))
            json.dumps(additional_params, allow_nan=False)
            hotkey = self.input_hotkey.get_key_sequence()
            quick_hotkey = self.input_quick_hotkey.get_key_sequence()
            validate_hotkeys(hotkey, quick_hotkey)
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Invalid Settings", str(exc))
            return

        if self.prompt_manager and not self._save_current_prompt():
            return
        config_before = deepcopy(self.config_manager.get_all())
        prompts_before = deepcopy(self.prompt_manager.prompts) if self.prompt_manager else None
        user_prompts_before = deepcopy(self.prompt_manager.user_prompts) if self.prompt_manager else None
        prompts_saved = False
        hotkeys_applied = False
        hotkeys_before = (self.hotkey_manager.hotkey, self.hotkey_manager.quick_hotkey) if self.hotkey_manager else None
        try:
            # Register first: a conflict must not leave unusable shortcuts on disk.
            if self.hotkey_manager and (hotkey, quick_hotkey) != hotkeys_before:
                self.hotkey_manager.set_hotkeys(hotkey, quick_hotkey)
                hotkeys_applied = True
            self.config_manager.set("api.base_url", base_url)
            self.config_manager.set("api.model", model)
            self.config_manager.set("api.timeout", timeout)
            self.config_manager.set("api.additional_params", additional_params)
            if self.clear_api_key.isChecked():
                self.config_manager.set("api.api_key_encrypted", "")
            elif api_key:
                self.config_manager.set_api_key(api_key)
            self.config_manager.set("hotkey.key", hotkey)
            self.config_manager.set("hotkey.quick_key", quick_hotkey)
            if self.prompt_manager and (self._prompt_drafts != prompts_before or self._reset_prompt_keys):
                for key, draft in self._prompt_drafts.items():
                    if key in self._reset_prompt_keys and draft == self.prompt_manager.default_prompts.get(key):
                        self.prompt_manager.reset_prompt(key)
                    elif draft != prompts_before.get(key):
                        self.prompt_manager.update_prompt(
                            key, name=draft["name"], template=draft["template"],
                            temperature=draft["temperature"]
                        )
                self.prompt_manager.save()
                prompts_saved = True
            self.config_manager.save()
        except Exception as exc:
            rollback_errors = []
            self.config_manager.replace_all(config_before)
            if self.prompt_manager:
                self.prompt_manager.prompts = prompts_before
                self.prompt_manager.user_prompts = user_prompts_before
                if prompts_saved:
                    try:
                        self.prompt_manager.save()
                    except Exception:
                        rollback_errors.append("the prompt file")
                        logger.exception("Failed to restore prompts after settings save failure")
            if hotkeys_applied:
                try:
                    self.hotkey_manager.set_hotkeys(*hotkeys_before)
                except Exception:
                    rollback_errors.append("the active shortcuts")
                    logger.exception("Failed to restore shortcuts after settings save failure")
            logger.exception("Failed to save settings")
            message = f"Failed to save settings: {exc}"
            if rollback_errors:
                message += "\n\nCould not restore " + " and ".join(rollback_errors) + ". Review settings before restarting."
            QMessageBox.critical(self, "Error", message)
            return
        self.settings_saved.emit(self.config_manager.get_all())
        self.accept()
