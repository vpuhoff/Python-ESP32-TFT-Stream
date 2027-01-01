# window_stream.py
"""
Захват окна через Windows Graphics Capture.

Картинка приходит от самого окна, поэтому его можно перекрыть или убрать на другой
рабочий стол. Нужна Windows 10 1903 или новее.
"""
import sys
import threading
import types

import numpy as np
from PIL import Image


def _load_library():
    if 'cv2' in sys.modules:
        from windows_capture import WindowsCapture
        return WindowsCapture
    # OpenCV нужен библиотеке только для записи кадров в файл, а занимает больше 100 МБ
    sys.modules['cv2'] = types.ModuleType('cv2')
    try:
        from windows_capture import WindowsCapture
    finally:
        del sys.modules['cv2']
    return WindowsCapture


class WindowStream:
    """Непрерывный захват одного окна; image() отдаёт последний кадр."""

    def __init__(self, handle, interval=0.05):
        self.handle = handle
        self.number = 0  # растёт с каждым кадром
        self.closed = False
        self._frame = None
        self._arrived = threading.Event()
        self._control = self._start(_load_library(), max(1, int(interval * 500)))

    def _start(self, library, interval_ms):
        # Убрать жёлтую рамку и ограничить частоту умеют не все версии Windows
        options = ({'draw_border': False, 'minimum_update_interval': interval_ms}, {'draw_border': False}, {})
        for number, extra in enumerate(options):
            capture = library(cursor_capture=False, window_hwnd=self.handle, **extra)
            capture.frame_handler = self._on_frame
            capture.closed_handler = self._on_closed
            try:
                return capture.start_free_threaded()
            except Exception as error:
                if number == len(options) - 1:
                    raise OSError(f'окно не захватывается: {error}') from error

    def _on_frame(self, frame, _control):
        self._frame = frame.frame_buffer
        self.number += 1
        self._arrived.set()

    def _on_closed(self):
        self.closed = True
        self._arrived.set()

    def image(self, timeout=0.0):
        """Последний кадр в RGB или None, если за timeout секунд не пришло ни одного."""
        if self._frame is None:
            self._arrived.wait(timeout)
        frame = self._frame
        if frame is None:
            return None
        height, width = frame.shape[:2]
        return Image.frombuffer('RGB', (width, height), np.ascontiguousarray(frame), 'raw', 'BGRX', 0, 1)

    def stop(self):
        try:
            self._control.stop()
        except Exception:  # захват уже закончился вместе с окном
            pass
        self._frame = None
