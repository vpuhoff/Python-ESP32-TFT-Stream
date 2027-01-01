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
    import win32con
    import win32gui
    import win32process

    import virtual_desktop
    from window_stream import WindowStream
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
    elsewhere: bool = False  # на другом рабочем столе


def _is_cloaked(handle):
    """Окно формально видимо, но не показывается (например, свёрнутое приложение UWP)."""
    value = wintypes.DWORD()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(handle), _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    return bool(value.value)


def is_elsewhere(handle):
    """Окно на другом рабочем столе. Скрытые системой приложения UWP сюда не относятся."""
    return IS_WINDOWS and _is_cloaked(handle) and virtual_desktop.is_elsewhere(handle)


def pauses_when_hidden(handle):
    """Chrome и программы на его основе не рисуют окно на другом рабочем столе."""
    return IS_WINDOWS and win32gui.GetClassName(handle).startswith('Chrome_WidgetWin')


def hide_window(handle):
    """Убирает окно на отдельный рабочий стол; там оно продолжает работать и захватываться."""
    virtual_desktop.hide(handle)
    if win32gui.IsIconic(handle):  # свёрнутое окно не рисуется, разворачиваем без активации
        win32gui.ShowWindow(handle, win32con.SW_SHOWNOACTIVATE)


def show_window(handle):
    """Возвращает окно на текущий рабочий стол."""
    virtual_desktop.restore(handle)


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
            if not title or not win32gui.IsWindowVisible(handle):
                continue
            if win32gui.GetClassName(handle) in _SYSTEM_WINDOW_CLASSES:
                continue
            elsewhere = is_elsewhere(handle)
            if not elsewhere and _is_cloaked(handle):
                continue
            windows.append(WindowInfo(handle, title, _process_name(handle), bool(win32gui.IsIconic(handle)), elsewhere))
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


class WindowFinder:
    """
    Ищет окно по заголовку (и процессу, если он задан).

    Найденное окно запоминается, поэтому смена заголовка, например при переключении вкладки,
    его не теряет.
    """

    def __init__(self, title, process=None, handle=None, interval=0.5):
        self.title = title
        self.process = process
        self._handle = handle
        self._interval = interval  # как часто искать пропавшее окно, сек
        self._last_search_time = None

    def find(self):
        if self._handle is not None and _window_exists(self._handle):
            return self._handle
        self._handle = None
        now = time.monotonic()
        if not self.title or (self._last_search_time is not None
                              and now - self._last_search_time < self._interval):
            return None
        self._last_search_time = now
        title = self.title.casefold()
        matches = [window for window in list_windows()
                   if title in window.title.casefold()
                   and (not self.process or window.process.casefold() == self.process.casefold())]
        if matches:
            matches.sort(key=lambda window: window.title.casefold() != title)  # точное совпадение первым
            self._handle = matches[0].handle
        return self._handle


class WindowScreenshotter:
    """
    Рисует на кадре содержимое окна.

    В Windows картинка приходит от самого окна (window_stream.py). Если такой захват
    не запустился, снимается область экрана, где окно находится.
    """
    FIRST_FRAME_TIMEOUT = 0.5  # сколько ждать первый кадр, сек

    def __init__(self, window_title=None, crop_alignment='center', window_process=None,
                 fallback_to_desktop=True, window_handle=None, resolution=(320, 240), interval=0.05, log=None):
        self.crop_alignment = crop_alignment
        self.fallback_to_desktop = fallback_to_desktop
        self.resolution = resolution
        self.handle = None  # окно, которое сейчас захватывается
        self._finder = WindowFinder(window_title, window_process, window_handle)
        self._interval = interval
        self._log = log or (lambda message, level='INFO': None)
        self._stream = None
        self._waited = False      # первый кадр этого захвата уже ждали
        self._unsupported = None  # окно, которое через WGC не захватывается
        self._fitted = None       # (номер кадра, размер), готовая картинка

    def _open_stream(self, handle):
        if self._stream and (self._stream.handle != handle or self._stream.closed):
            self.stop()
        if self._stream is None and IS_WINDOWS and handle != self._unsupported:
            try:
                self._stream = WindowStream(handle, self._interval)
            except Exception as error:
                self._unsupported = handle
                self._log(f'Windows Graphics Capture не запустился, снимаю область экрана: {error}', 'WARN')
        return self._stream

    def _stream_frame(self, handle, size):
        """Готовая картинка из потока окна или None."""
        stream = self._open_stream(handle)
        if stream is None:
            return None
        key = stream.number, size
        if self._fitted is None or self._fitted[0] != key:
            image = stream.image(0 if self._waited else self.FIRST_FRAME_TIMEOUT)
            self._waited = True
            if image is None:
                return None
            self._fitted = key, fit_image(image, size, self.crop_alignment)
        return self._fitted[1]

    def _window_frame(self, handle, size):
        """Картинка окна или None, если сейчас её получить нельзя."""
        if IS_WINDOWS and win32gui.IsIconic(handle):
            return None
        frame = self._stream_frame(handle, size)
        if frame is not None:
            return frame
        if IS_WINDOWS and _is_cloaked(handle):
            return None  # окна на экране нет, на его месте видно что-то другое
        image = grab_window(handle)
        return fit_image(image, size, self.crop_alignment) if image else None

    def draw_frame(self, target_image):
        handle = self.handle = self._finder.find()
        frame = None
        if handle is None:
            self.stop()
        else:
            frame = self._window_frame(handle, target_image.size)
        if frame is None and self.fallback_to_desktop:
            frame = fit_image(grab_region(), target_image.size, self.crop_alignment)
        if frame is not None:
            target_image.paste(frame, (0, 0))
        elif handle is None:
            draw_message(target_image, 'Окно не найдено')
        elif IS_WINDOWS and not win32gui.IsIconic(handle):
            draw_message(target_image, 'Окно не отдаёт картинку')
        else:
            draw_message(target_image, 'Окно свёрнуто')

    def stop(self):
        if self._stream:
            self._stream.stop()
        self._stream = None
        self._waited = False
        self._fitted = None
