"""Native Win32 clipboard helpers with Clipboard History opt-out support."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import sys
import time


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
_OPEN_TIMEOUT_S = 0.5
_OPEN_RETRY_S = 0.01
_HISTORY_EXCLUSION_FORMATS = (
    'ExcludeClipboardContentFromMonitorProcessing',
    'CanIncludeInClipboardHistory',
    'CanUploadClipboardContentToCloud',
)


if sys.platform == 'win32':
    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    _user32.GetClipboardOwner.argtypes = []
    _user32.GetClipboardOwner.restype = wintypes.HWND
    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = wintypes.LPVOID
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL

    _EXCLUSION_FORMAT_IDS = tuple(
        fmt for fmt in (_user32.RegisterClipboardFormatW(name) for name in _HISTORY_EXCLUSION_FORMATS) if fmt
    )
else:
    _user32 = None
    _kernel32 = None
    _EXCLUSION_FORMAT_IDS = ()


@contextmanager
def _owner_window():
    hwnd = _user32.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, None, None, None, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield hwnd
    finally:
        _user32.DestroyWindow(hwnd)


@contextmanager
def _open_clipboard(hwnd=None):
    deadline = time.monotonic() + _OPEN_TIMEOUT_S
    opened = False
    while True:
        if _user32.OpenClipboard(hwnd):
            opened = True
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(_OPEN_RETRY_S)
    if not opened:
        raise OSError('Could not open the Windows clipboard.')
    try:
        yield
    finally:
        _user32.CloseClipboard()


def _set_raw_format(fmt: int, data: bytes) -> None:
    handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    ptr = _kernel32.GlobalLock(handle)
    if not ptr:
        _kernel32.GlobalFree(handle)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        _kernel32.GlobalUnlock(handle)
    if not _user32.SetClipboardData(fmt, handle):
        _kernel32.GlobalFree(handle)
        raise ctypes.WinError(ctypes.get_last_error())


def copy_text(text: str, *, exclude_from_history: bool = False) -> None:
    """Write Unicode text to the Windows clipboard."""
    if sys.platform != 'win32':
        raise RuntimeError('Native Windows clipboard is only supported on Windows.')
    value = str(text)
    with _owner_window() as hwnd, _open_clipboard(hwnd):
        if not _user32.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())
        if value:
            encoded = value.encode('utf-16-le') + b'\x00\x00'
            _set_raw_format(CF_UNICODETEXT, encoded)
        if exclude_from_history:
            zero_dword = (0).to_bytes(4, 'little')
            for fmt in _EXCLUSION_FORMAT_IDS:
                _set_raw_format(fmt, zero_dword)


def paste_text() -> str:
    """Read Unicode text from the Windows clipboard, or empty string if unavailable."""
    if sys.platform != 'win32':
        raise RuntimeError('Native Windows clipboard is only supported on Windows.')
    with _open_clipboard(None):
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ''
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return ''
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)


def clipboard_sequence() -> int:
    return _user32.GetClipboardSequenceNumber() if _user32 is not None else 0


def clipboard_owner() -> int:
    return _user32.GetClipboardOwner() if _user32 is not None else 0
