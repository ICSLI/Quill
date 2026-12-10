"""Validate native keyboard input with no real SendInput calls."""

import ctypes
import unittest
from unittest.mock import Mock

from app import windows_input as native


class WindowsInputTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.batches = []
        self.results = []
        def send(count, inputs, size):
            self.assertEqual(size, ctypes.sizeof(native.INPUT))
            self.assertTrue(all(entry.type == native.INPUT_KEYBOARD for entry in inputs))
            self.batches.append([(entry.ki.wVk, entry.ki.dwFlags) for entry in inputs])
            self.scans.append([entry.ki.wScan for entry in inputs])
            return self.results.pop(0) if self.results else count
        self.scans = []
        self.api.MapVirtualKeyW.side_effect = lambda vk, mode: vk ^ 0x10
        self.api.SendInput.side_effect = send
        self.keyboard = native.WindowsKeyboard(api=self.api)

    def test_windows_input_layout_for_32_and_64_bit_pointers(self):
        for pointer, size, offset in ((ctypes.c_uint32, 28, 4), (ctypes.c_uint64, 40, 8)):
            with self.subTest(pointer_bits=ctypes.sizeof(pointer) * 8):
                structure = native._input_type(pointer)
                self.assertEqual(ctypes.sizeof(structure), size)
                self.assertEqual(structure.value.offset, offset)
        self.assertEqual(ctypes.sizeof(native.INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)

    def test_copy_and_paste_ordering(self):
        for letter in ('c', 'v'):
            with self.subTest(letter=letter):
                self.keyboard.shortcut(letter)
                vk = ord(letter.upper())
                self.assertEqual(self.batches[-1], [(0xA2, 0), (vk, 0), (vk, 2), (0xA2, 2)])
                self.assertEqual(self.scans[-1], [0xA2 ^ 0x10, vk ^ 0x10, vk ^ 0x10, 0xA2 ^ 0x10])

    def test_zero_or_partial_input_is_an_error_and_attempts_key_up(self):
        for sent in range(4):
            with self.subTest(accepted=sent):
                self.batches.clear()
                self.results = [sent, 2]
                with self.assertRaisesRegex(RuntimeError, f'Windows accepted {sent} of 4'):
                    self.keyboard.shortcut('v')
                self.assertEqual(self.batches[-1], [(ord('V'), 2), (0xA2, 2)])

    def test_failed_key_up_keeps_the_original_input_error(self):
        self.results = [1, 0]
        with self.assertRaisesRegex(RuntimeError, 'Windows accepted 1 of 4'):
            self.keyboard.shortcut('c')
        self.assertEqual(len(self.batches), 2)

    def test_releases_left_and_right_modifiers_with_extended_flags(self):
        self.keyboard.release_modifiers()
        self.assertEqual(self.batches, [[(0xA2, 2), (0xA3, 3), (0xA4, 2), (0xA5, 3),
                                        (0xA0, 2), (0xA1, 2), (0x5B, 3), (0x5C, 3)]])

    def test_modifier_release_failure_is_reported(self):
        self.results = [0]
        with self.assertRaisesRegex(RuntimeError, 'Windows accepted 0 of 8'):
            self.keyboard.release_modifiers()

    def test_unsupported_shortcut_sends_nothing(self):
        with self.assertRaises(ValueError):
            self.keyboard.shortcut('x')
        self.api.SendInput.assert_not_called()


class WindowsClipboardTests(unittest.TestCase):
    def test_copy_text_registers_history_exclusion_formats_only_when_requested(self):
        from unittest.mock import patch
        from app import windows_clipboard as clip

        recorded_formats = []
        fake_user32 = Mock()
        fake_user32.CreateWindowExW.return_value = 101
        fake_user32.OpenClipboard.return_value = True
        fake_user32.EmptyClipboard.return_value = True
        fake_user32.SetClipboardData.side_effect = lambda fmt, handle: (recorded_formats.append(fmt) or handle)

        with patch.object(clip, '_user32', fake_user32), \
             patch.object(clip, '_EXCLUSION_FORMAT_IDS', (50001, 50002, 50003)), \
             patch.object(clip, '_set_raw_format', side_effect=lambda fmt, data: recorded_formats.append((fmt, data))):
            clip.copy_text('hello', exclude_from_history=False)
            self.assertEqual([fmt for fmt, _ in recorded_formats], [clip.CF_UNICODETEXT])
            recorded_formats.clear()
            clip.copy_text('QUILL_CLIPBOARD_x', exclude_from_history=True)
            self.assertEqual([fmt for fmt, _ in recorded_formats], [clip.CF_UNICODETEXT, 50001, 50002, 50003])
            self.assertTrue(all(data == b'\x00\x00\x00\x00' for fmt, data in recorded_formats[1:]))
            fake_user32.CloseClipboard.assert_called()
            fake_user32.DestroyWindow.assert_called_with(101)


if __name__ == '__main__':
    unittest.main()
