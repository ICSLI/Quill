"""Windows-owned hotkeys delivered through Qt's existing message loop."""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication
from core.diagnostics import record


MOD_ALT = 1
MOD_CONTROL = 2
MOD_SHIFT = 4
MOD_WIN = 8
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_ID_START = 0x5100
_ID_END = 0xBFFF
_active_ids = set()

_MODIFIER_ALIASES = {
    'alt': 'alt',
    'ctrl': 'ctrl', 'control': 'ctrl',
    'shift': 'shift',
    'cmd': 'cmd', 'win': 'cmd', 'super': 'cmd',
}
_MODIFIER_BITS = {
    'alt': MOD_ALT, 'ctrl': MOD_CONTROL,
    'shift': MOD_SHIFT, 'cmd': MOD_WIN,
}
_SPECIAL_VK = {
    'backspace': 0x08, 'tab': 0x09, 'enter': 0x0D, 'return': 0x0D,
    'pause': 0x13, 'caps_lock': 0x14, 'esc': 0x1B, 'escape': 0x1B,
    'space': 0x20, 'page_up': 0x21, 'page_down': 0x22,
    'end': 0x23, 'home': 0x24,
    'left': 0x25, 'up': 0x26, 'right': 0x27, 'down': 0x28,
    'print_screen': 0x2C, 'insert': 0x2D, 'delete': 0x2E,
    'menu': 0x5D, 'num_lock': 0x90, 'scroll_lock': 0x91,
    **{f'f{n}': 0x6F + n for n in range(1, 25)},
}


def _allocate_id():
    for candidate in range(_ID_START, _ID_END + 1):
        if candidate not in _active_ids:
            _active_ids.add(candidate)
            return candidate
    raise RuntimeError('Windows hotkey identifiers exhausted. Restart Quill.')


def _release_id(identifier):
    _active_ids.discard(identifier)


def _user32():
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    api.RegisterHotKey.restype = wintypes.BOOL
    api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    api.UnregisterHotKey.restype = wintypes.BOOL
    api.VkKeyScanW.argtypes = [wintypes.WCHAR]
    api.VkKeyScanW.restype = ctypes.c_short
    return api


def parse_chord(value: str):
    """Parse a shortcut string like '<ctrl>+<space>' into a canonical token frozenset."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('A main shortcut is required.')
    parts = [part.strip() for part in value.split('+')]
    if not parts or any(not part for part in parts):
        raise ValueError('Invalid shortcut: ' + value)

    tokens = []
    for part in parts:
        if part.startswith('<') and part.endswith('>'):
            inner = part[1:-1].strip().lower()
            if not inner:
                raise ValueError('Invalid shortcut: ' + value)
            if inner in _MODIFIER_ALIASES:
                tokens.append(('mod', _MODIFIER_ALIASES[inner]))
            elif inner in _SPECIAL_VK:
                tokens.append(('vk', _SPECIAL_VK[inner]))
            elif inner.isdigit():
                tokens.append(('vk', int(inner)))
            else:
                raise ValueError('Invalid shortcut: ' + value)
        elif len(part) == 1:
            char = part.lower() if part.isalpha() else part
            tokens.append(('char', char))
        else:
            raise ValueError('Invalid shortcut: ' + value)

    chord = frozenset(tokens)
    if len(chord) != len(tokens):
        raise ValueError('A shortcut cannot contain the same key twice.')
    modifiers = [token for token in chord if token[0] == 'mod']
    keys = [token for token in chord if token[0] != 'mod']
    if not modifiers or len(keys) != 1:
        raise ValueError('Use at least one modifier and exactly one other key.')
    return chord


def shortcut_spec(chord, api=None):
    """Resolve a parsed chord to Windows (modifiers, vk) without registering it."""
    modifiers, vk = 0, None
    for kind, value in chord:
        if kind == 'mod':
            modifiers |= _MODIFIER_BITS[value]
        elif kind == 'vk':
            vk = value
        elif kind == 'char':
            try:
                mapped = (api or _user32()).VkKeyScanW(value)
            except (TypeError, ValueError, ctypes.ArgumentError) as exc:
                raise ValueError('The shortcut key is unavailable on this keyboard layout.') from exc
            if mapped == -1:
                raise ValueError('The shortcut key is unavailable on this keyboard layout.')
            vk = mapped & 0xff
            # VkKeyScan uses shift/control/alt bits; RegisterHotKey uses alt/control/shift.
            state = (mapped >> 8) & 7
            modifiers |= (MOD_SHIFT if state & 1 else 0) | (MOD_CONTROL if state & 2 else 0) | (MOD_ALT if state & 4 else 0)
    if vk is None or not 1 <= vk <= 254:
        raise ValueError('The shortcut needs a valid Windows key.')
    if vk == 0x7b:
        raise ValueError('F12 is reserved by Windows for debugging. Choose another key.')
    return modifiers, vk


class WindowsHotkeys(QAbstractNativeEventFilter):
    """Register only configured chords; never track ordinary keystrokes."""

    def __init__(self):
        super().__init__()
        self._app = QCoreApplication.instance()
        if self._app is None:
            raise RuntimeError('Hotkeys require the application message loop.')
        self._api = _user32()
        self._registrations = {}
        self._callbacks = {}
        self._installed = False

    @property
    def running(self):
        return bool(self._callbacks)

    def set_bindings(self, bindings):
        requested = {}
        for chord, callback in bindings.items():
            spec = shortcut_spec(chord, self._api)
            if spec in requested:
                raise ValueError('The shortcuts resolve to the same Windows key combination.')
            requested[spec] = callback
        added = {}
        if not self._installed:
            self._app.installNativeEventFilter(self)
            self._installed = True
        try:
            for spec in requested:
                if spec not in self._registrations:
                    identifier = _allocate_id()
                    modifiers, vk = spec
                    if not self._api.RegisterHotKey(None, identifier, modifiers | MOD_NOREPEAT, vk):
                        _release_id(identifier)
                        error = ctypes.get_last_error()
                        raise RuntimeError(
                            f'Windows could not register a shortcut (error {error}). '
                            'Another application may already use it. Choose another shortcut in Settings.'
                        )
                    added[spec] = identifier
        except Exception:
            for identifier in added.values():
                self._api.UnregisterHotKey(None, identifier)
                _release_id(identifier)
            if not self._registrations:
                self._app.removeNativeEventFilter(self)
                self._installed = False
            raise
        registrations = {spec: self._registrations.get(spec, added.get(spec)) for spec in requested}
        for spec, identifier in self._registrations.items():
            if spec not in requested:
                self._api.UnregisterHotKey(None, identifier)
                _release_id(identifier)
        self._registrations = registrations
        self._callbacks = {registrations[spec]: callback for spec, callback in requested.items()}
        record('hotkeys.registered', count=len(self._callbacks))

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) not in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        callback = self._callbacks.get(msg.wParam) if msg.message == WM_HOTKEY else None
        if callback is None:
            return False, 0
        record('hotkey.received')
        callback()
        return True, 0

    def stop(self):
        record('hotkeys.stopped', count=len(self._registrations))
        for identifier in self._registrations.values():
            self._api.UnregisterHotKey(None, identifier)
            _release_id(identifier)
        self._registrations.clear()
        self._callbacks.clear()
        if self._installed:
            self._app.removeNativeEventFilter(self)
            self._installed = False
