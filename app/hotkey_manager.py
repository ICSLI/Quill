"""Global shortcuts registered with Windows instead of a keyboard hook."""

import logging

from PySide6.QtCore import QObject, Signal
from app.windows_hotkeys import (
    MOD_ALT, MOD_CONTROL, MOD_SHIFT,
    WindowsHotkeys, parse_chord, shortcut_spec,
)
from core.diagnostics import record


logger = logging.getLogger(__name__)
_RESERVED_SPECS = frozenset({
    (MOD_ALT, 0x73),                  # Alt+F4
    (MOD_CONTROL | MOD_ALT, 0x2E),    # Ctrl+Alt+Delete
    (MOD_CONTROL | MOD_SHIFT, 0x1B),  # Ctrl+Shift+Esc
})
# RegisterHotKey also intercepts the synthetic copy/paste used by TextWorker.
# Compare Windows specifications so numeric aliases and keyboard layouts agree.
_CLIPBOARD_SHORTCUTS = frozenset({(MOD_CONTROL, ord('C')), (MOD_CONTROL, ord('V'))})


def _parse_hotkey(value):
    chord = parse_chord(value)
    spec = shortcut_spec(chord)
    if spec in _RESERVED_SPECS:
        raise ValueError('This shortcut is reserved by Windows.')
    return chord, spec


def validate_hotkeys(hotkey: str, quick_hotkey: str = ''):
    """Validate both shortcut strings without changing a running listener."""
    _, main_spec = _parse_hotkey(hotkey)
    if not isinstance(quick_hotkey, str):
        raise ValueError('The quick shortcut must be text.')
    quick_spec = _parse_hotkey(quick_hotkey)[1] if quick_hotkey else None
    if main_spec in _CLIPBOARD_SHORTCUTS or quick_spec in _CLIPBOARD_SHORTCUTS:
        raise ValueError('Ctrl+C and Ctrl+V are used by Quill to copy and replace text. Choose another shortcut.')
    if main_spec == quick_spec:
        raise ValueError('Main and quick shortcuts must be different.')


class HotkeyManager(QObject):
    hotkey_pressed = Signal()
    quick_hotkey_pressed = Signal()

    def __init__(self):
        super().__init__()
        self.listener = None
        self.hotkey = '<ctrl>+<space>'
        self.quick_hotkey = ''
        self.is_active = True

    def start(self, hotkey=None, quick_hotkey=None):
        main = self.hotkey if hotkey is None else hotkey
        quick = self.quick_hotkey if quick_hotkey is None else quick_hotkey
        validate_hotkeys(main, quick)
        bindings = {parse_chord(main): self._on_hotkey_activated}
        if quick:
            bindings[parse_chord(quick)] = self._on_quick_hotkey_activated
        if self.is_active:
            listener = self.listener or WindowsHotkeys()
            listener.set_bindings(bindings)
            self.listener = listener
        self.hotkey, self.quick_hotkey = main, quick
        logger.info('Windows hotkeys configured: main=%s, quick=%s, active=%s', main, quick or 'disabled', self.is_active)

    def stop(self):
        if self.listener is not None:
            self.listener.stop()
            self.listener = None

    def set_hotkeys(self, hotkey=None, quick_hotkey=None):
        self.start(hotkey, quick_hotkey)

    def pause(self):
        # Release OS registrations so paused Quill does not swallow shortcuts.
        self.stop()
        self.is_active = False

    def resume(self):
        self.is_active = True
        try:
            self.start()
        except Exception:
            self.is_active = False
            raise

    def _on_hotkey_activated(self):
        if self.is_active:
            try:
                self.hotkey_pressed.emit()
            except Exception:
                record('hotkey.callback_failed')
                logger.exception('Error in main hotkey callback')

    def _on_quick_hotkey_activated(self):
        if self.is_active:
            try:
                self.quick_hotkey_pressed.emit()
            except Exception:
                record('quick_hotkey.callback_failed')
                logger.exception('Error in quick hotkey callback')

    def is_running(self):
        return self.listener is not None and self.listener.running
