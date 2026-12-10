"""
시스템 트레이 관리자

Windows 시스템 트레이 아이콘과 메뉴를 관리합니다.
"""

import logging
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QSystemTrayIcon, QMenu
from PySide6.QtGui import QIcon, QAction, QPixmap, QPainter, QColor, QFont
from PySide6.QtCore import QObject, Signal, Qt, QSize

from core.paths import find_icon


logger = logging.getLogger(__name__)
_TOOLTIP_IDLE = "Quill - AI Writing Assistant"
_TOOLTIP_BUSY = "Quill - Working... (right-click to cancel)"


class TrayManager(QObject):
    """시스템 트레이 관리자"""

    # Signals
    settings_requested = Signal()
    copy_response_requested = Signal()
    cancel_requested = Signal()
    pause_toggled = Signal(bool)  # True: paused, False: resumed
    quit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self.tray_icon: Optional[QSystemTrayIcon] = None
        self.tray_menu: Optional[QMenu] = None
        self.is_paused: bool = False
        self._is_busy: bool = False
        self._response_available = False
        self._base_icon: Optional[QIcon] = None
        self._busy_icon: Optional[QIcon] = None

        # 액션들
        self.action_cancel: Optional[QAction] = None
        self.action_settings: Optional[QAction] = None
        self.action_copy_response: Optional[QAction] = None
        self.action_pause: Optional[QAction] = None
        self.action_quit: Optional[QAction] = None

        logger.debug("TrayManager initialized")

    def _create_default_icon(self) -> QIcon:
        """기본 아이콘 생성 (텍스트 기반)"""
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setBrush(QColor("#007ACC"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(2, 2, 28, 28)

        painter.setPen(QColor("#FFFFFF"))
        font = QFont("Arial", 16, QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "Q")

        painter.end()
        return QIcon(pixmap)

    def _create_busy_icon(self, base_icon: QIcon) -> QIcon:
        """작업 중 상태를 표시하는 뱃지 포함 아이콘 생성"""
        pixmap = base_icon.pixmap(QSize(32, 32))
        if pixmap.isNull():
            pixmap = QPixmap(32, 32)
            pixmap.fill(Qt.GlobalColor.transparent)
        else:
            pixmap = pixmap.copy()

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#F59E0B"))
        painter.setPen(QColor("#1E1E1E"))
        painter.drawEllipse(18, 18, 12, 12)
        painter.end()
        return QIcon(pixmap)

    def create_tray_icon(self, icon_path: Optional[str] = None):
        """트레이 아이콘 생성"""
        if self.tray_icon is not None:
            self.tray_icon.hide()
            self.tray_icon.setContextMenu(None)
            self.tray_icon.deleteLater()
            self.tray_icon = None

        if self.tray_menu is not None:
            self.tray_menu.deleteLater()
            self.tray_menu = None

        self.action_cancel = None
        self.action_settings = None
        self.action_copy_response = None
        self.action_pause = None
        self.action_quit = None

        resolved_path = Path(icon_path) if icon_path is not None else find_icon()
        if resolved_path is None or not resolved_path.exists():
            logger.warning("Icon file not found: %s, creating default icon", resolved_path)
            icon = self._create_default_icon()
        else:
            icon = QIcon(str(resolved_path))

        if icon.isNull():
            icon = self._create_default_icon()
        self._base_icon = icon
        self._busy_icon = self._create_busy_icon(icon)

        self.tray_icon = QSystemTrayIcon(self._busy_icon if self._is_busy else self._base_icon, self)
        self.tray_icon.setToolTip(_TOOLTIP_BUSY if self._is_busy else _TOOLTIP_IDLE)

        self._create_menu()
        self.tray_icon.show()
        logger.info("Tray icon created and shown")

    def _create_menu(self):
        """트레이 메뉴 생성"""
        self.tray_menu = QMenu()

        self.action_cancel = QAction("Cancel Current Request", self.tray_menu)
        self.action_cancel.setVisible(self._is_busy)
        self.action_cancel.setEnabled(self._is_busy)
        self.action_cancel.triggered.connect(self.cancel_requested)
        self.tray_menu.addAction(self.action_cancel)

        self.action_settings = QAction("Settings", self.tray_menu)
        self.action_settings.triggered.connect(self._on_settings_clicked)
        self.tray_menu.addAction(self.action_settings)

        self.action_copy_response = QAction("Copy Last Response", self.tray_menu)
        self.action_copy_response.setEnabled(self._response_available)
        self.action_copy_response.triggered.connect(self.copy_response_requested)
        self.tray_menu.addAction(self.action_copy_response)

        self.tray_menu.addSeparator()

        self.action_pause = QAction("Resume" if self.is_paused else "Pause", self.tray_menu)
        self.action_pause.triggered.connect(self._on_pause_clicked)
        self.tray_menu.addAction(self.action_pause)

        self.tray_menu.addSeparator()

        self.action_quit = QAction("Quit", self.tray_menu)
        self.action_quit.triggered.connect(self._on_quit_clicked)
        self.tray_menu.addAction(self.action_quit)

        self.tray_icon.setContextMenu(self.tray_menu)
        logger.debug("Tray menu created with actions")

    def set_busy(self, busy: bool):
        """AI 요청 진행 상태 표시 전환"""
        self._is_busy = busy
        if self.action_cancel is not None:
            self.action_cancel.setVisible(busy)
            self.action_cancel.setEnabled(busy)
        if self.tray_icon is not None:
            icon = self._busy_icon if busy else self._base_icon
            if icon is not None:
                self.tray_icon.setIcon(icon)
            self.tray_icon.setToolTip(_TOOLTIP_BUSY if busy else _TOOLTIP_IDLE)

    def set_response_available(self):
        self._response_available = True
        if self.action_copy_response is not None:
            self.action_copy_response.setEnabled(True)

    def _on_settings_clicked(self):
        logger.debug("Settings menu clicked")
        self.settings_requested.emit()

    def _on_pause_clicked(self):
        self.is_paused = not self.is_paused

        if self.is_paused:
            self.action_pause.setText("Resume")
            logger.info("Application paused")
        else:
            self.action_pause.setText("Pause")
            logger.info("Application resumed")

        self.pause_toggled.emit(self.is_paused)

    def _on_quit_clicked(self):
        logger.info("Quit requested")
        self.quit_requested.emit()

    def is_visible(self) -> bool:
        return bool(self.tray_icon and self.tray_icon.isVisible())

    def show_message(self, title: str, message: str, icon=QSystemTrayIcon.MessageIcon.Information):
        """트레이 알림 표시"""
        if self.tray_icon and self.tray_icon.isVisible():
            self.tray_icon.showMessage(title, message, icon, 3000)

    def set_paused(self, paused: bool):
        self.is_paused = paused
        if self.action_pause:
            self.action_pause.setText("Resume" if paused else "Pause")

    def hide(self):
        if self.tray_icon:
            self.tray_icon.hide()

    def show(self):
        if self.tray_icon:
            self.tray_icon.show()
