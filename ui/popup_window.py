"""
메인 팝업 윈도우

마우스 위치에 표시되는 메인 UI입니다.
빠른 작업 버튼과 프롬프트 입력칸을 포함합니다.
"""

import logging
from html import escape
from time import perf_counter
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QTextEdit, QLabel, QFrame, QSizePolicy, QStyle, QStyleOptionButton
)
from PySide6.QtCore import Qt, Signal, QEvent, QTimer, QSize
from PySide6.QtGui import QKeyEvent, QScreen, QIcon, QFontMetrics, QGuiApplication

from core.diagnostics import record
from core.paths import find_icon
from ui.styles import apply_dark_theme


logger = logging.getLogger(__name__)
_PREVIEW_WIDTH = 190
_FONT_SAMPLE = "Quill 한글"


class PopupWindow(QWidget):
    """메인 팝업 윈도우"""

    # Signal: 작업 요청 (prompt_key, text, instruction)
    action_requested = Signal(str, str, str)

    def __init__(self, parent=None):
        """PopupWindow 초기화"""
        super().__init__(parent)

        self.selected_text = ""
        self._action_submitted = False
        self._ime_composing = False
        self._action_buttons = {}
        self._default_action_names = {}
        self._action_names = {}
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._update_preview)
        self._preview_fonts_ready = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Popup  # 외부 클릭 시 자동 닫기
        )

        self._setup_ui()
        apply_dark_theme(self)

        logger.debug("PopupWindow initialized")

    def _setup_ui(self):
        """UI 구성"""
        self.setFixedWidth(280)

        layout = QVBoxLayout()
        layout.setSpacing(8)
        layout.setContentsMargins(12, 12, 12, 12)

        # 헤더 섹션 (아이콘 + 텍스트 미리보기)
        header_layout = QHBoxLayout()
        header_layout.setSpacing(10)

        self.icon_container = QLabel()
        self.icon_container.setObjectName("iconContainer")
        self.icon_container.setFixedSize(40, 40)
        self.icon_container.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._load_icon()
        header_layout.addWidget(self.icon_container)

        text_info_layout = QVBoxLayout()
        text_info_layout.setSpacing(2)

        self.preview_label = QLabel("Select text to process")
        self.preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_label.setObjectName("previewLabel")
        preview_policy = self.preview_label.sizePolicy()
        preview_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.preview_label.setSizePolicy(preview_policy)
        text_info_layout.addWidget(self.preview_label)

        self.char_count_label = QLabel("0 characters")
        self.char_count_label.setObjectName("subtitleLabel")
        text_info_layout.addWidget(self.char_count_label)

        header_layout.addLayout(text_info_layout, 1)
        layout.addLayout(header_layout)

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)

        # 빠른 작업 버튼 (2행)
        quick_actions_1 = QHBoxLayout()
        quick_actions_1.setSpacing(8)

        self.btn_grammar = QPushButton("Grammar Check")
        self.btn_grammar.setObjectName("quickActionButton")
        self.btn_grammar.clicked.connect(lambda: self._emit_action("grammar_check"))
        quick_actions_1.addWidget(self.btn_grammar)

        self.btn_rewrite = QPushButton("Rewrite")
        self.btn_rewrite.setObjectName("quickActionButton")
        self.btn_rewrite.clicked.connect(lambda: self._emit_action("rewrite"))
        quick_actions_1.addWidget(self.btn_rewrite)

        layout.addLayout(quick_actions_1)

        quick_actions_2 = QHBoxLayout()
        quick_actions_2.setSpacing(8)

        self.btn_summarize = QPushButton("Summarize")
        self.btn_summarize.setObjectName("quickActionButton")
        self.btn_summarize.clicked.connect(lambda: self._emit_action("summarize"))
        quick_actions_2.addWidget(self.btn_summarize)

        self.btn_translate = QPushButton("Translate")
        self.btn_translate.setObjectName("quickActionButton")
        self.btn_translate.clicked.connect(lambda: self._emit_action("translate"))
        quick_actions_2.addWidget(self.btn_translate)

        layout.addLayout(quick_actions_2)

        self._action_buttons = {
            self.btn_grammar: "grammar_check", self.btn_rewrite: "rewrite",
            self.btn_summarize: "summarize", self.btn_translate: "translate",
        }
        for button, key in self._action_buttons.items():
            self._default_action_names[key] = button.text()
            button.setSizePolicy(QSizePolicy.Policy.Ignored, button.sizePolicy().verticalPolicy())
            button.installEventFilter(self)

        separator2 = QFrame()
        separator2.setFrameShape(QFrame.Shape.HLine)
        separator2.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator2)

        prompt_label = QLabel("Custom Instruction:")
        prompt_label.setObjectName("subtitleLabel")
        layout.addWidget(prompt_label)

        self.prompt_input = QTextEdit()
        self.prompt_input.setPlaceholderText(
            "Enter custom instruction here...\n"
            "(Press Enter to send, Shift+Enter for newline)"
        )
        self.prompt_input.setAcceptRichText(False)
        self.prompt_input.setFixedHeight(80)
        self.prompt_input.installEventFilter(self)
        layout.addWidget(self.prompt_input)

        self.btn_send = QPushButton("Send")
        self.btn_send.setObjectName("sendButton")
        self.btn_send.setFixedHeight(36)
        self.btn_send.clicked.connect(lambda: self._emit_action("custom"))
        self.prompt_input.textChanged.connect(self._update_send_enabled)
        self.btn_send.setEnabled(False)
        layout.addWidget(self.btn_send)

        help_label = QLabel("Press ESC to close")
        help_label.setObjectName("subtitleLabel")
        help_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(help_label)

        self.setLayout(layout)

    def eventFilter(self, obj, event):
        """이벤트 필터 - 버튼 레이블 줄임 및 prompt_input Enter/Shift+Enter 처리"""
        if event.type() in (
            QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.StyleChange,
            QEvent.Type.DevicePixelRatioChange,
        ) and obj in self._action_buttons:
            self._update_action_label(obj)

        if obj == self.prompt_input and event.type() == QEvent.Type.InputMethod:
            self._ime_composing = bool(event.preeditString())
        if obj == self.prompt_input and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._ime_composing:
                    return False
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    return False
                self._emit_action("custom")
                return True

        return super().eventFilter(obj, event)

    def set_prompt_names(self, names: dict):
        """Use saved names for existing actions without changing their prompt keys."""
        self._action_names = {
            key: names.get(key) if isinstance(names.get(key), str) and names[key].strip() else default
            for key, default in self._default_action_names.items()
        }
        for button in self._action_buttons:
            self._update_action_label(button)

    def _update_action_label(self, button):
        key = self._action_buttons[button]
        name = self._action_names.get(key, self._default_action_names[key])
        option = QStyleOptionButton()
        option.initFrom(button)
        contents = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
        label = button.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, max(0, contents.width()))
        button.setText(label.replace("&", "&&"))
        # Qt interprets markup in tooltips, so keep user-entered names as text.
        button.setToolTip(f"<span>{escape(name, quote=False)}</span>")

    def keyPressEvent(self, event: QKeyEvent):
        """키 입력 이벤트: ESC로 닫기"""
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def _load_icon(self):
        """아이콘 로드 및 설정"""
        icon_path = find_icon(prefer_alpha=True)
        if icon_path is None:
            logger.warning("Could not load icon for popup header")
            return
        icon = QIcon(str(icon_path))
        if icon.isNull():
            logger.warning("Could not load icon for popup header")
            return
        pixmap = icon.pixmap(QSize(64, 64))
        if pixmap.isNull():
            logger.warning("Could not load icon for popup header")
            return
        scaled_pixmap = pixmap.scaled(
            36, 36,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.icon_container.setPixmap(scaled_pixmap)
        logger.debug("Loaded icon from: %s", icon_path)

    def prepare_preview_fonts(self):
        """Warm up primary preview font metrics without painting or blocking long."""
        if not self._preview_fonts_ready:
            QFontMetrics(self.preview_label.font()).horizontalAdvance(_FONT_SAMPLE)
            self._preview_fonts_ready = True

    def _update_preview(self):
        if not self.isVisible() or not self.selected_text:
            return
        start = perf_counter()
        prefix = self.selected_text[:256]
        snippet = " ".join(prefix.splitlines())
        if len(prefix) < len(self.selected_text):
            snippet += "\u2026"
        metrics = QFontMetrics(self.preview_label.font())
        width = min(_PREVIEW_WIDTH, self.preview_label.contentsRect().width())
        available = max(0, width - metrics.horizontalAdvance('""'))
        preview = metrics.elidedText(snippet, Qt.TextElideMode.ElideRight, available)
        self.preview_label.setText(f'"{preview}"')
        record('ui.preview_updated', elapsed_ms=round((perf_counter() - start) * 1000),
               fonts_prepared=self._preview_fonts_ready)

    def hideEvent(self, event):
        if not self.isVisible():
            self._preview_timer.stop()
            self.selected_text = ""
            self._ime_composing = False
            self.preview_label.clear()
        super().hideEvent(event)

    def show_at_position(self, x: int, y: int, text: str):
        """특정 위치에 팝업 표시"""
        self._preview_timer.stop()
        self.selected_text = text
        self._action_submitted = False
        self._ime_composing = False

        self.prompt_input.clear()

        # Show a stable first frame without measuring the selected text.
        self.preview_label.setText("Selected text" if text else "Select text to process")
        count = len(text)
        self.char_count_label.setText("1 character" if count == 1 else f"{count} characters")

        screen = self._get_screen_at(x, y)
        self.adjustSize()

        if screen:
            screen_geometry = screen.availableGeometry()
            popup_width = self.width()
            popup_height = self.height()

            new_x = x
            new_y = y + 20

            if new_x + popup_width > screen_geometry.right() + 1:
                new_x = screen_geometry.right() + 1 - popup_width
            if new_y + popup_height > screen_geometry.bottom() + 1:
                new_y = y - popup_height - 10
            if new_x < screen_geometry.left():
                new_x = screen_geometry.left()
            new_y = max(screen_geometry.top(), min(new_y, screen_geometry.bottom() + 1 - popup_height))
            self.move(new_x, new_y)
        else:
            self.move(x, y + 20)

        self.prompt_input.setFocus(Qt.FocusReason.PopupFocusReason)
        self.show()
        self.raise_()
        self.activateWindow()

        if text:
            self._preview_timer.start(0)

        logger.debug("Popup shown at (%s, %s), text length: %s", x, y, len(text))

    def _get_screen_at(self, x: int, y: int) -> QScreen:
        """특정 좌표의 스크린 가져오기"""
        for screen in QGuiApplication.screens():
            if screen.geometry().contains(x, y):
                return screen
        return QGuiApplication.primaryScreen()

    def _emit_action(self, prompt_key: str):
        """작업 시그널 발생"""
        if self._action_submitted or not self.selected_text.strip():
            return
        if self._ime_composing:
            QGuiApplication.inputMethod().commit()
            if self._ime_composing:
                return
        instruction = self.prompt_input.toPlainText().strip()
        if prompt_key == "custom" and not instruction:
            self.prompt_input.setFocus()
            return
        self._action_submitted = True
        selected_text = self.selected_text
        self.prompt_input.clear()
        self.hide()
        # Return focus to the source before the application starts replacement.
        self.action_requested.emit(prompt_key, selected_text, instruction)

    def _update_send_enabled(self):
        self.btn_send.setEnabled(bool(self.prompt_input.toPlainText().strip()))
