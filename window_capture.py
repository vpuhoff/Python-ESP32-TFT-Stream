# window_capture.py
"""Список открытых окон и захват выбранного окна."""
import sys
import time
from dataclasses import dataclass

import mss
from PIL import Image, ImageDraw, ImageFont

IS_WINDOWS = sys.platform == 'win32'
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
    import psutil
    import win32gui
    import win32process
else:
    import pygetwindow as gw

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_SYSTEM_WINDOW_CLASSES = {'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'}


@dataclass(frozen=True)
class WindowInfo:
    handle: object
    title: str
    process: str      # имя исполняемого файла; пусто, если неизвестно
    minimized: bool


def _is_cloaked(handle):
    """Окно формально видимо, но не показывается (например, свёрнутое приложение UWP)."""
    value = wintypes.DWORD()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(handle), _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    return bool(value.value)


def _process_name(handle):
    try:
        return psutil.Process(win32process.GetWindowThreadProcessId(handle)[1]).name()
    except (psutil.Error, ValueError):
        return ''


def list_windows():
    """Открытые окна с заголовком; свёрнутые в конце списка."""
    if not IS_WINDOWS:
        windows = [WindowInfo(w, w.title, '', bool(w.isMinimized)) for w in gw.getAllWindows() if w.title]
    else:
        handles = []
        win32gui.EnumWindows(lambda handle, _: handles.append(handle), None)
        windows = []
        for handle in handles:
            title = win32gui.GetWindowText(handle)
            if not title or not win32gui.IsWindowVisible(handle) or _is_cloaked(handle):
                continue
            if win32gui.GetClassName(handle) in _SYSTEM_WINDOW_CLASSES:
                continue
            windows.append(WindowInfo(handle, title, _process_name(handle), bool(win32gui.IsIconic(handle))))
    return sorted(windows, key=lambda window: window.minimized)


def _window_exists(handle):
    if IS_WINDOWS:
        return bool(win32gui.IsWindow(handle) and win32gui.IsWindowVisible(handle))
    return any(window == handle for window in gw.getAllWindows())


def _window_bounds(handle):
    """Область экрана с окном без невидимых рамок. None, если окно свёрнуто."""
    if not IS_WINDOWS:
        if handle.isMinimized:
            return None
        left, top, right, bottom = handle.left, handle.top, handle.right, handle.bottom
    else:
        if win32gui.IsIconic(handle):
            return None
        rect = wintypes.RECT()
        failed = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(handle), _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
        if failed:
            left, top, right, bottom = win32gui.GetWindowRect(handle)
        else:
            left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    if right <= left or bottom <= top:
        return None
    return {'left': left, 'top': top, 'width': right - left, 'height': bottom - top}


def grab_region(region=None):
    """Снимок области экрана; None означает весь рабочий стол."""
    with mss.mss() as sct:
        shot = sct.grab(region or sct.monitors[0])
        return Image.frombytes('RGB', shot.size, shot.bgra, 'raw', 'BGRX')


def grab_window(handle):
    """Снимок окна или None, если оно закрыто или свёрнуто."""
    if not _window_exists(handle):
        return None
    bounds = _window_bounds(handle)
    return grab_region(bounds) if bounds else None


def fit_image(image, size, crop_alignment='center'):
    """
    Обрезает изображение под пропорции size и масштабирует.
    crop_alignment='fit' показывает изображение целиком, с чёрными полями.
    """
    width, height = image.size
    if crop_alignment == 'fit':
        scale = min(size[0] / width, size[1] / height)
        inner = max(1, round(width * scale)), max(1, round(height * scale))
        canvas = Image.new('RGB', size)
        canvas.paste(image.resize(inner, Image.Resampling.LANCZOS), ((size[0] - inner[0]) // 2, (size[1] - inner[1]) // 2))
        return canvas
    target_aspect = size[0] / size[1]
    if abs(width / height - target_aspect) > 0.01:
        if width / height > target_aspect:
            new_width = max(1, int(height * target_aspect))
            left = {'left': 0, 'right': width - new_width}.get(crop_alignment, (width - new_width) // 2)
            image = image.crop((left, 0, left + new_width, height))
        else:
            new_height = max(1, int(width / target_aspect))
            top = (height - new_height) // 2
            image = image.crop((0, top, width, top + new_height))
    return image.resize(size, Image.Resampling.LANCZOS)


def _message_font(size):
    for name in ('segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf'):  # во встроенном шрифте нет кириллицы
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def draw_message(image, message):
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, *image.size), fill=(17, 19, 24))
    size = max(10, image.size[1] // 12)
    font = _message_font(size)
    width = font.getlength(message)
    if width > image.size[0] * 0.9:  # на вертикальном экране текст иначе не помещается
        font = _message_font(max(8, int(size * image.size[0] * 0.9 / width)))
    draw.text((image.size[0] / 2, image.size[1] / 2), message, font=font, fill=(170, 175, 190), anchor='mm')


class WindowScreenshotter:
    """
    Рисует на кадре содержимое окна.

    Окно ищется по заголовку (и процессу, если он задан). Найденное окно запоминается,
    поэтому смена заголовка, например при переключении вкладки, захват не прерывает.
    """
    SEARCH_INTERVAL = 0.5  # как часто искать пропавшее окно, сек

    def __init__(self, window_title=None, crop_alignment='center', window_process=None,
                 fallback_to_desktop=True, window_handle=None, resolution=(320, 240)):
        self.window_title = window_title
        self.window_process = window_process
        self.crop_alignment = crop_alignment
        self.fallback_to_desktop = fallback_to_desktop
        self.resolution = resolution
        self._handle = window_handle
        self._last_search_time = None

    def _find_window(self):
        if self._handle is not None and _window_exists(self._handle):
            return self._handle
        self._handle = None
        now = time.monotonic()
        if not self.window_title or (self._last_search_time is not None
                                     and now - self._last_search_time < self.SEARCH_INTERVAL):
            return None
        self._last_search_time = now
        title = self.window_title.casefold()
        matches = [window for window in list_windows()
                   if title in window.title.casefold()
                   and (not self.window_process or window.process.casefold() == self.window_process.casefold())]
        if matches:
            matches.sort(key=lambda window: window.title.casefold() != title)  # точное совпадение первым
            self._handle = matches[0].handle
        return self._handle

    def draw_frame(self, target_image):
        handle = self._find_window()
        screenshot = None
        if handle is not None:
            screenshot = grab_window(handle)
        if screenshot is None and self.fallback_to_desktop:
            screenshot = grab_region()
        if screenshot is None:
            message = 'Окно свёрнуто' if handle is not None else 'Окно не найдено'
            draw_message(target_image, message)
            return
        target_image.paste(fit_image(screenshot, target_image.size, self.crop_alignment), (0, 0))
