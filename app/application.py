"""
Quill 메인 애플리케이션

모든 컴포넌트를 통합하고 전체 워크플로우를 조율합니다.
"""

from enum import Enum
import logging
import threading
from time import monotonic, perf_counter

from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon
from PySide6.QtCore import Slot, Signal, QTimer, Qt
from PySide6.QtGui import QCursor, QIcon

# Core modules
from core.config_manager import ConfigManager
from core.ai_provider import (
    APIProviderError, DEFAULT_TIMEOUT, OAICompatibleProvider, RequestCancelledError,
)
from core.paths import find_icon
from core.prompt_manager import PromptManager
from core.diagnostics import record, record_exception

# App modules
from app.hotkey_manager import HotkeyManager
from app.text_processor import TextProcessor
from app.tray_manager import TrayManager
from app import windows_clipboard as clipboard

# UI modules
from ui.onboarding_window import OnboardingWindow
from ui.settings_window import SettingsWindow
from ui.popup_window import PopupWindow
from ui.preload import prepare_hidden_window
from ui.styles import apply_dark_theme


logger = logging.getLogger(__name__)
_PREVIEW_FONT_WARMUP_DELAY_MS = 1000
_BUSY_CANCEL_WINDOW_S = 3.0


class AppState(Enum):
    IDLE = "idle"
    EXTRACTING = "extracting"
    AI_REQUESTING = "ai_requesting"
    REPLACING = "replacing"
    SHUTTING_DOWN = "shutting_down"


class QuillApp(QApplication):
    """Quill 메인 애플리케이션 클래스"""

    # Signal: 스레드 안전한 AI 요청 완료 전달
    # (request_id, response, error, status_code, timed_out, cancelled)
    _ai_completed = Signal(int, str, str, int, bool, bool)

    def __init__(self, argv):
        """QuillApp 초기화"""
        super().__init__(argv)
        self._start_paused = "--paused" in argv

        # 마지막 창이 닫혀도 앱 종료 안 함 (트레이 앱)
        self.setQuitOnLastWindowClosed(False)

        # 앱 전역 다크 테마 및 아이콘 설정 (다이얼로그와 트레이 메뉴 포함)
        apply_dark_theme(self)
        self._set_app_icon()

        logger.info("Quill application starting...")

        # 매니저 초기화
        self.config_manager = ConfigManager()
        self.ai_provider = OAICompatibleProvider()
        self.prompt_manager = PromptManager()

        self.hotkey_manager = HotkeyManager()
        self.text_processor = TextProcessor()
        self.tray_manager = TrayManager()

        # UI 윈도우
        self.onboarding_window = None
        self.settings_window = None
        self.popup_window = None
        self._preview_font_timer = QTimer(self)
        self._preview_font_timer.setSingleShot(True)
        self._preview_font_timer.timeout.connect(self._preload_preview_fonts)

        # 실행 상태 관리
        self._state = AppState.IDLE
        self._request_id: int = 0
        self._last_busy_hotkey_at: float = 0.0
        self._last_prompt_key: str = ""
        self._last_instruction: str = ""
        self._quick_mode: bool = False
        self._request_thread = None
        self._api_setup_error = ""
        self._last_response = ""

        # Signal/Slot 연결
        self._connect_signals()
        self.aboutToQuit.connect(self._cleanup)

        # 첫 실행 확인
        if not self.config_manager.is_configured():
            logger.info("First run detected, showing onboarding")
            self._show_onboarding()
        else:
            logger.info("Configuration found, starting application")
            self._start_app(config_loaded=True)

    @property
    def _shutting_down(self) -> bool:
        return self._state == AppState.SHUTTING_DOWN

    @property
    def _is_busy(self) -> bool:
        return self._state in (AppState.EXTRACTING, AppState.AI_REQUESTING, AppState.REPLACING)

    def _set_state(self, state: AppState) -> None:
        self._state = state
        if state != AppState.AI_REQUESTING:
            self._last_busy_hotkey_at = 0.0
        self.tray_manager.set_busy(state == AppState.AI_REQUESTING)

    def _set_app_icon(self):
        """애플리케이션 아이콘 설정"""
        icon_path = find_icon()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
            logger.debug("Application icon set: %s", icon_path)
        else:
            logger.warning("Application icon file not found")

    def _connect_signals(self):
        """Signal/Slot 연결"""
        self.hotkey_manager.hotkey_pressed.connect(self._on_hotkey_pressed)
        self.hotkey_manager.quick_hotkey_pressed.connect(self._on_quick_hotkey_pressed)

        self.text_processor.text_extracted.connect(self._on_text_extracted)
        self.text_processor.text_replaced.connect(self._on_text_replaced)
        self.text_processor.operation_failed.connect(self._on_text_operation_failed)

        self.tray_manager.cancel_requested.connect(self._cancel_ai_request)
        self.tray_manager.settings_requested.connect(self._show_settings)
        self.tray_manager.copy_response_requested.connect(self._copy_last_response)
        self.tray_manager.pause_toggled.connect(self._on_pause_toggled)
        self.tray_manager.quit_requested.connect(self._on_quit_requested)

        self._ai_completed.connect(self._on_ai_completed)
        logger.debug("All signals connected")

    def _show_onboarding(self):
        """온보딩 창 표시"""
        self.onboarding_window = OnboardingWindow(recovering_settings=self.config_manager.config_path.exists())
        self.onboarding_window.setup_completed.connect(self._on_onboarding_completed)
        self.onboarding_window.rejected.connect(self._on_onboarding_cancelled)
        self.onboarding_window.show()

    @Slot()
    def _on_onboarding_cancelled(self):
        """온보딩 취소 시 앱 종료"""
        logger.info("Onboarding cancelled, quitting application")
        self.quit()

    @Slot(str, str, str)
    def _on_onboarding_completed(self, base_url: str, api_key: str, model: str):
        """온보딩 완료 시"""
        try:
            self.config_manager.create_default_config(base_url=base_url, model=model, api_key=api_key)
            logger.info("Onboarding completed, configuration saved")
            self._start_app(config_loaded=True)
        except Exception as e:
            logger.error("Error completing onboarding: %s", e)
            QMessageBox.critical(
                None,
                "Error",
                f"Failed to save configuration: {e}"
            )
            self.quit()

    def _start_app(self, *, config_loaded: bool = False):
        """애플리케이션 시작"""
        try:
            if not config_loaded:
                self.config_manager.load()

            # Keep recovery controls available even if Windows rejects a shortcut.
            self.tray_manager.create_tray_icon()
            self._configure_provider()
            self._create_popup_window()
            if self._start_paused:
                self.hotkey_manager.pause()
                self.tray_manager.set_paused(True)
            hotkey = self.config_manager.get("hotkey.key", "<ctrl>+<space>")
            quick_hotkey = self.config_manager.get("hotkey.quick_key", "")
            try:
                self.hotkey_manager.start(hotkey, quick_hotkey)
            except (ValueError, RuntimeError, OSError) as exc:
                self.hotkey_manager.pause()
                self.tray_manager.set_paused(True)
                logger.warning("Starting paused because shortcuts are unavailable: %s", exc)
                self.tray_manager.show_message(
                    "Quill shortcuts unavailable",
                    "Quill is paused. Open Settings from the tray, choose another shortcut, then Resume."
                )

            logger.info("Quill application started successfully")
            self._preview_font_timer.start(_PREVIEW_FONT_WARMUP_DELAY_MS)

        except Exception as e:
            logger.error("Error starting application: %s", e)
            record_exception('startup.failed', e.__traceback__, exc_type=type(e))
            QMessageBox.critical(
                None,
                "Error",
                f"Failed to start application: {e}\n\nPlease check your configuration."
            )
            QTimer.singleShot(0, self.quit)

    def _check_hotkey_ready(self, event_name: str) -> bool:
        """Return True when a shortcut may begin extraction, or handle busy cancellation."""
        if self._state == AppState.AI_REQUESTING and self.activeModalWidget() is None:
            now = monotonic()
            if self._last_busy_hotkey_at and now - self._last_busy_hotkey_at <= _BUSY_CANCEL_WINDOW_S:
                self._cancel_ai_request()
                return False
            self._last_busy_hotkey_at = now
            record(event_name, shutting_down=False, ai_busy=True, modal=False)
            self.tray_manager.show_message(
                "Quill is working",
                "Waiting for the AI response. Press the shortcut again or use the tray menu to cancel."
            )
            return False

        if self._shutting_down or self._state == AppState.REPLACING or self.activeModalWidget() is not None:
            record(event_name, shutting_down=self._shutting_down,
                   ai_busy=self._state in (AppState.AI_REQUESTING, AppState.REPLACING),
                   modal=self.activeModalWidget() is not None)
            return False
        if self._state == AppState.EXTRACTING:
            record(event_name, extraction_busy=True)
            return False
        if self.popup_window is not None and self.popup_window.isVisible():
            record(event_name, popup_open=True)
            return False
        return True

    @Slot()
    def _on_hotkey_pressed(self):
        """메인 핫키가 눌렸을 때"""
        if not self._check_hotkey_ready('hotkey.ignored'):
            return
        self._quick_mode = False
        self._begin_extraction()

    @Slot()
    def _on_quick_hotkey_pressed(self):
        """빠른 반복 핫키가 눌렸을 때"""
        if not self._check_hotkey_ready('quick_hotkey.ignored'):
            return

        if not self._last_prompt_key:
            logger.debug("No previous action, falling back to normal popup")
            self._quick_mode = False
            self._begin_extraction()
            return

        if not self.prompt_manager.get_prompt_info(self._last_prompt_key):
            logger.warning("Previous prompt '%s' no longer exists", self._last_prompt_key)
            self.tray_manager.show_message(
                "Quick Repeat",
                f"Previous prompt '{self._last_prompt_key}' no longer exists."
            )
            self._last_prompt_key = ""
            return

        self._quick_mode = True
        self._begin_extraction()

    def _begin_extraction(self):
        self._set_state(AppState.EXTRACTING)
        record('extraction.started', quick=self._quick_mode)
        try:
            self.text_processor.extract_selected_text()
        except Exception as exc:
            self._on_text_operation_failed(str(exc))

    def _create_popup_window(self):
        """팝업 윈도우 생성 및 워밍업"""
        if self.popup_window is not None:
            return

        self.popup_window = PopupWindow()
        self.popup_window.action_requested.connect(self._on_action_requested)
        self._refresh_popup_prompt_names()

        try:
            prepare_hidden_window(self.popup_window)
            record('ui.popup_preloaded')
        except Exception:
            record('ui.popup_preload_failed')
            logger.exception('Could not preload popup; normal opening remains available')

        logger.debug("Popup window pre-created")

    @Slot(str)
    def _on_text_extracted(self, text: str):
        """텍스트 추출 완료 시"""
        if self._shutting_down:
            return
        self._set_state(AppState.IDLE)
        record('extraction.completed', characters=len(text))

        if not text:
            logger.debug("No text selected, ignoring hotkey")
            self._quick_mode = False
            return

        if self._quick_mode:
            self._quick_mode = False
            self._on_action_requested(self._last_prompt_key, text, self._last_instruction)
            return

        if self.popup_window is None:
            self._create_popup_window()

        cursor_pos = QCursor.pos()
        start = perf_counter()
        self.popup_window.show_at_position(cursor_pos.x(), cursor_pos.y(), text)
        record('ui.popup_shown', elapsed_ms=round((perf_counter() - start) * 1000))

    @Slot(str, str, str)
    def _on_action_requested(self, prompt_key: str, text: str, instruction: str):
        """사용자가 작업을 요청했을 때"""
        if self._shutting_down or self._state != AppState.IDLE or not text.strip():
            return
        if self._api_setup_error:
            self._notify_error("Quill API setup", self._api_setup_error)
            return
        try:
            # Capture settings and prompts on the GUI thread before starting work.
            messages = self.prompt_manager.get_messages(prompt_key, text, instruction)
            temperature = self.prompt_manager.get_temperature(prompt_key)
            additional_params = self.config_manager.get("api.additional_params", {})
        except Exception as exc:
            self._notify_error("Invalid Action", str(exc))
            return

        self._request_id += 1
        request_id = self._request_id
        self._set_state(AppState.AI_REQUESTING)
        record('ai.started')
        self._last_prompt_key = prompt_key
        self._last_instruction = instruction
        self._request_thread = threading.Thread(
            target=self._process_ai_request,
            args=(request_id, messages, temperature, additional_params),
            daemon=True,
        )
        try:
            self._request_thread.start()
        except Exception as exc:
            self._set_state(AppState.IDLE)
            self._notify_error("AI Request Failed", str(exc))

    @Slot()
    def _cancel_ai_request(self):
        """진행 중인 AI 요청을 즉시 취소"""
        if self._state != AppState.AI_REQUESTING:
            return
        self._request_id += 1
        self._set_state(AppState.IDLE)
        self.ai_provider.cancel_active()
        record('ai.cancelled')
        self.tray_manager.show_message("Request Cancelled", "The in-progress AI request was cancelled.")

    def _process_ai_request(self, request_id, messages, temperature, additional_params):
        response, error = "", ""
        status_code, timed_out, cancelled = 0, False, False
        try:
            response = self.ai_provider.complete(messages, temperature, None, additional_params)
        except RequestCancelledError:
            cancelled = True
        except APIProviderError as exc:
            error = str(exc)
            status_code = exc.status_code
            timed_out = exc.timed_out
        except Exception as exc:
            record_exception('ai.unexpected_failure', exc.__traceback__, exc_type=type(exc))
            error = "Quill could not complete the request. Check Settings and try again."
        finally:
            if self._shutting_down:
                self.ai_provider.close()
            else:
                self._ai_completed.emit(request_id, response, error, status_code, timed_out, cancelled)

    @Slot(int, str, str, int, bool, bool)
    def _on_ai_completed(
        self,
        request_id: int,
        response: str,
        error: str,
        status_code: int = 0,
        timed_out: bool = False,
        cancelled: bool = False,
    ):
        if self._shutting_down or request_id != self._request_id:
            return
        record(
            'ai.completed',
            failed=bool(error),
            timed_out=timed_out,
            cancelled=cancelled,
            status_code=status_code,
            characters=len(response),
        )
        if cancelled:
            self._set_state(AppState.IDLE)
            return
        if error:
            self._set_state(AppState.IDLE)
            self._notify_error("AI Request Failed", error)
            return
        if not response.strip():
            self._set_state(AppState.IDLE)
            self._notify_error("AI Request Failed", "The API returned an empty response.")
            return
        # Keep the request busy until clipboard replacement finishes or fails.
        self._last_response = response
        self._set_state(AppState.REPLACING)
        self.tray_manager.set_response_available()
        record('replacement.started')
        try:
            self.text_processor.replace_text(response)
        except Exception as exc:
            self._on_text_operation_failed(str(exc))

    @Slot()
    def _on_text_replaced(self):
        record('replacement.sent')
        if not self._shutting_down:
            self._set_state(AppState.IDLE)
        logger.info("Paste shortcut sent")

    @Slot()
    def _copy_last_response(self):
        if self._shutting_down or not self._last_response:
            return
        if self._is_busy:
            self.tray_manager.show_message("Quill is busy", "Wait for the current operation before copying the response.")
            return
        self._copy_response(self._last_response)

    def _copy_response(self, response):
        try:
            clipboard.copy_text(response)
        except Exception as exc:
            record_exception('ui.response_copy_failed', exc.__traceback__, exc_type=type(exc))
            self._notify_error("Copy Response Failed", "Could not open the clipboard. Try copying the response again.")

    @Slot(str)
    def _on_text_operation_failed(self, message: str):
        response = self._last_response if self._state == AppState.REPLACING else ""
        record('text_operation.failed', response_available=bool(response))
        self._quick_mode = False
        if not self._shutting_down:
            self._set_state(AppState.IDLE)
            self._notify_error("Text Operation Failed", message, response=response)

    def _show_settings(self):
        """설정 창 표시"""
        if self._shutting_down:
            return
        if self._is_busy:
            self.tray_manager.show_message("Quill is busy", "Wait for the current text operation to finish before changing settings.")
            return
        logger.debug("Showing settings window")

        start = perf_counter()
        window = self._create_settings_window()
        window.show()
        window.raise_()
        window.activateWindow()
        record('ui.settings_shown', elapsed_ms=round((perf_counter() - start) * 1000))

    def _create_settings_window(self):
        if self.settings_window is not None:
            return self.settings_window

        window = SettingsWindow(
            self.config_manager,
            self.prompt_manager,
            hotkey_manager=self.hotkey_manager,
        )
        window.settings_saved.connect(self._on_settings_saved)
        window.finished.connect(self._on_settings_closed)
        self.settings_window = window
        return window

    def _preload_preview_fonts(self):
        if self._shutting_down or self.popup_window is None:
            return
        if (self._is_busy
                or self.activeModalWidget() is not None or self.activePopupWidget() is not None
                or self.popup_window.isVisible()
                or (self.settings_window is not None and self.settings_window.isVisible())):
            self._preview_font_timer.start(_PREVIEW_FONT_WARMUP_DELAY_MS)
            return
        try:
            start = perf_counter()
            self.popup_window.prepare_preview_fonts()
            record('ui.preview_fonts_prepared', elapsed_ms=round((perf_counter() - start) * 1000))
        except Exception as exc:
            record_exception('ui.preview_fonts_failed', exc.__traceback__, exc_type=type(exc))

    @Slot(int)
    def _on_settings_closed(self, result):
        window = self.settings_window
        self.settings_window = None
        if window is not None:
            window.deleteLater()

    def _refresh_popup_prompt_names(self):
        if self.popup_window is not None:
            names = {key: info['name'] for key, info in self.prompt_manager.prompts.items()}
            self.popup_window.set_prompt_names(names)

    def _notify_api_setup_error(self):
        self.tray_manager.show_message("Quill API setup", self._api_setup_error)

    def _configure_provider(self):
        try:
            api_key = self.config_manager.get_api_key()
        except RuntimeError:
            record('api.key_unavailable')
            self._api_setup_error = ("Quill could not read the saved API key. Open Settings to enter it again "
                                     "or remove it if your API does not require one.")
        else:
            try:
                self.ai_provider.configure(
                    self.config_manager.get("api.base_url"),
                    api_key,
                    self.config_manager.get("api.model"),
                    timeout=self.config_manager.get("api.timeout", DEFAULT_TIMEOUT),
                )
            except Exception as exc:
                record_exception('api.setup_failed', exc.__traceback__, exc_type=type(exc))
                self._api_setup_error = "Quill could not set up the API connection. Check the Base URL, model, and API key in Settings."
            else:
                self._api_setup_error = ""
                return
        self._notify_api_setup_error()

    @Slot(dict)
    def _on_settings_saved(self, settings: dict):
        """설정 저장 완료 시"""
        logger.info("Settings saved, reloading configuration")
        try:
            self._configure_provider()
            self._refresh_popup_prompt_names()
            logger.info("Configuration reloaded successfully")
        except Exception as e:
            logger.error("Error reloading configuration: %s", e)
            QMessageBox.warning(
                None,
                "Warning",
                f"Settings saved but failed to reload:\n{e}\n\nPlease restart Quill."
            )

    @Slot(bool)
    def _on_pause_toggled(self, paused: bool):
        """일시 중지 토글 시"""
        if paused:
            self.hotkey_manager.pause()
            logger.info("Application paused")
        else:
            try:
                self.hotkey_manager.resume()
            except Exception as exc:
                self.tray_manager.set_paused(True)
                self._notify_error("Shortcut Registration Failed", str(exc))
                return
            logger.info("Application resumed")

    def _on_quit_requested(self):
        """종료 요청 시"""
        logger.info("Quit requested")
        if self._state == AppState.AI_REQUESTING:
            dialog = QMessageBox()
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setWindowTitle("Quit Quill")
            dialog.setText("An AI request is still in progress. Quit Quill anyway?")
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            if dialog.exec() != QMessageBox.StandardButton.Yes:
                return
        self.quit()

    @Slot()
    def _cleanup(self):
        """Release resources on every exit path, including startup failures."""
        if self._shutting_down:
            return
        self._state = AppState.SHUTTING_DOWN
        self._request_id += 1
        self._preview_font_timer.stop()
        self.hotkey_manager.stop()
        self.text_processor.cleanup()
        self.tray_manager.hide()
        for window in (self.popup_window, self.settings_window, self.onboarding_window):
            if window is not None:
                window.hide()
        # Never close an HTTP client while its request is still running.
        # A live worker closes it in its finally block instead.
        if self._request_thread is None or not self._request_thread.is_alive():
            self.ai_provider.close()
        logger.info("Cleanup complete")

    def _notify_error(self, title: str, message: str, *, response: str = ""):
        """Show a non-blocking tray alert for transient errors; keep a dialog for response recovery."""
        if not response and self.tray_manager.is_visible():
            self.tray_manager.show_message(title, message, QSystemTrayIcon.MessageIcon.Warning)
            return
        self._show_error_dialog(title, message, response=response)

    def _show_error_dialog(self, title: str, message: str, *, response: str = ""):
        """에러 또는 응답 복구 다이얼로그 표시 (메인 스레드에서)"""
        record('dialog.opened')
        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setText(message)
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        if response:
            dialog.setIcon(QMessageBox.Icon.Warning)
            dialog.setInformativeText("Your AI response is available below. You can copy it and paste it manually.")
            dialog.setDetailedText(response)
            dialog.setStandardButtons(QMessageBox.StandardButton.Close)
            copy_button = dialog.addButton("Copy Response", QMessageBox.ButtonRole.ActionRole)
            copy_button.clicked.connect(lambda: self._copy_response(response))
        else:
            dialog.setIcon(QMessageBox.Icon.Critical)
            dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.raise_()
        dialog.activateWindow()
        dialog.exec()
        record('dialog.closed')
