# browser_capture.py
"""
Передача вкладки браузера на дисплей.

Приложение отдаёт локальную страницу (web/share_tab.html). На ней пользователь выбирает вкладку
в стандартном окне Chrome, и страница присылает сюда уменьшенные кадры. Вкладка передаётся,
даже если её закрывают другие окна или открыта другая вкладка.

Сервер доступен только с этого компьютера и принимает кадры только от своей страницы.
"""
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler

from PIL import Image

import app_paths
from event_log import EVENT_LOG
from local_http import QuickHTTPServer
from window_capture import draw_message, fit_image

DEFAULT_PORT = 8890
SOURCE_NAME = 'Вкладка Chrome'
WEB_DIR = os.path.join(app_paths.RESOURCE_DIR, 'web')
PAGES = {
    '/': ('share_tab.html', 'text/html; charset=utf-8'),
    '/share_tab_worker.js': ('share_tab_worker.js', 'text/javascript; charset=utf-8'),
}
MAX_SIDE = 4096
SILENCE_TIMEOUT = 6.0   # страница отзывается раз в секунду; дольше молчит, значит закрыта
READ_TIMEOUT = 2.0      # кадры нужны, пока их забирает хотя бы один дисплей


class TabReceiver:
    """Принимает кадры от страницы и хранит последний."""

    def __init__(self, port):
        self.port = port
        self._lock = threading.Lock()
        self.closed = False
        self._session = None
        self._image = None
        self._frame_id = 0
        self._sequence = -1  # номер последнего кадра у страницы
        self._last_contact = 0.0
        self._readers = {}  # дисплей -> (когда забирал кадр, размер, интервал)
        self._server = QuickHTTPServer(('127.0.0.1', port), _Handler)
        self._server.receiver = self
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name='TabReceiver')
        self._thread.start()

    @property
    def url(self):
        return f'http://localhost:{self.port}/'

    @property
    def sharing(self):
        with self._lock:
            return self._is_sharing()

    def _is_sharing(self):
        return self._session is not None and time.monotonic() - self._last_contact < SILENCE_TIMEOUT

    def close(self):
        self.closed = True  # открытые соединения завершатся при следующем запросе
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    # --- Для дисплея ---

    def read(self, reader, target_size, interval):
        """Возвращает (номер, кадр) или None, если вкладка не передаётся."""
        with self._lock:
            self._readers[reader] = time.monotonic(), target_size, interval
            if not self._is_sharing() or self._image is None:
                return None
            return self._frame_id, self._image

    # --- Для страницы ---

    def begin(self, session):
        """Новая передача заменяет прежнюю, даже если та идёт с другой страницы."""
        with self._lock:
            self._session, self._image, self._sequence = session, None, -1
            self._last_contact = time.monotonic()
        EVENT_LOG.add('INFO', SOURCE_NAME, 'Передача вкладки началась')
        return self._state()

    def accept(self, session, image=None, sequence=None):
        """Принимает кадр или сигнал «я на связи». None, если передачу ведёт другая страница."""
        with self._lock:
            if self._session is None:
                self._session, self._sequence = session, -1  # приложение перезапустили, а страница осталась открытой
            elif session != self._session:
                return None
            self._last_contact = time.monotonic()
            # Страница шлёт несколько кадров сразу, и старый может прийти после нового
            if image is not None and (sequence is None or sequence > self._sequence):
                self._sequence = self._sequence if sequence is None else sequence
                self._image = image
                self._frame_id += 1
        return self._state()

    def end(self, session):
        with self._lock:
            if session != self._session:
                return
            self._session = self._image = None
        EVENT_LOG.add('INFO', SOURCE_NAME, 'Передача вкладки остановлена')

    def _state(self):
        with self._lock:
            now = time.monotonic()
            active = {reader: entry for reader, entry in self._readers.items() if now - entry[0] < READ_TIMEOUT}
            self._readers = active
            # Вкладку могут показывать несколько дисплеев: кадра должно хватить самому большому
            sizes = [size for _, size, _ in active.values()] or [(320, 240)]
            return {
                'active': bool(active),
                'needFrame': self._image is None,
                'width': max(width for width, _ in sizes),
                'height': max(height for _, height in sizes),
                'interval': round(min((interval for _, _, interval in active.values()), default=0.05) * 1000),
            }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'  # одно соединение на все кадры
    disable_nagle_algorithm = True
    wbufsize = -1
    timeout = 30

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # браузер закрыли посреди запроса

    def _reply(self, status, body=b'', content_type='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        if status >= 400:
            self.close_connection = True
            self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)

    def _own_hosts(self):
        port = self.server.server_port
        return f'localhost:{port}', f'127.0.0.1:{port}'

    def do_GET(self):
        page = PAGES.get(self.path.split('?')[0])
        if self.headers.get('Host') not in self._own_hosts() or page is None:
            return self._reply(404)
        with open(os.path.join(WEB_DIR, page[0]), 'rb') as file:
            self._reply(200, file.read(), page[1])

    def do_POST(self):
        # Чужой сайт не должен подсунуть картинку на дисплей: проверяем, что пишет наша страница
        host, session = self.headers.get('Host'), self.headers.get('X-Session')
        if host not in self._own_hosts() or self.headers.get('Origin') != f'http://{host}' or not session:
            return self._reply(403)
        try:
            length = int(self.headers.get('Content-Length', 0))
            width, height = int(self.headers.get('X-Width', 0)), int(self.headers.get('X-Height', 0))
            sequence = int(self.headers['X-Sequence']) if 'X-Sequence' in self.headers else None
        except ValueError:
            return self._reply(400)
        is_frame = self.path == '/frame'
        expected = width * height * 4 if is_frame else 0
        if length != expected or (is_frame and not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE)):
            return self._reply(400)
        body = self.rfile.read(length)
        if len(body) != length:
            self.close_connection = True
            return None

        receiver = self.server.receiver
        if receiver.closed:
            return self._reply(503)
        if self.path == '/start':
            state = receiver.begin(session)
        elif is_frame:
            state = receiver.accept(session, Image.frombytes('RGB', (width, height), body, 'raw', 'RGBX'), sequence)
        elif self.path == '/ping':
            state = receiver.accept(session)
        elif self.path == '/stop':
            receiver.end(session)
            state = {}
        else:
            return self._reply(404)
        if state is None:
            return self._reply(409)
        return self._reply(200, json.dumps(state).encode())


class TabCapture:
    """Рисует на кадре переданную вкладку."""

    def __init__(self, receiver, crop_alignment='center', resolution=(320, 240), interval=0.05):
        self._receiver = receiver
        self.crop_alignment = crop_alignment
        self.resolution = resolution
        self._interval = interval
        self._frame_id = None
        self._fitted = None

    def draw_frame(self, target_image):
        frame = self._receiver.read(id(self), target_image.size, self._interval)
        if frame is None:
            draw_message(target_image, 'Вкладка не выбрана')
            return
        frame_id, image = frame
        if frame_id != self._frame_id or self._fitted.size != target_image.size:
            self._fitted = fit_image(image, target_image.size, self.crop_alignment)
            self._frame_id = frame_id
        target_image.paste(self._fitted, (0, 0))


_receivers = {}
_receivers_lock = threading.Lock()


def get_receiver(port=DEFAULT_PORT):
    """
    Общий приёмник для порта. Он переживает переподключения платы и смену источника,
    поэтому вкладку не приходится выбирать заново.
    """
    with _receivers_lock:
        if port not in _receivers:
            try:
                _receivers[port] = TabReceiver(port)
            except OSError as error:
                raise OSError(f'не удалось открыть порт {port} для приёма вкладки: {error}') from error
            EVENT_LOG.add('INFO', SOURCE_NAME, f'Страница выбора вкладки: {_receivers[port].url}')
            print(f'[INFO][{SOURCE_NAME}] Чтобы выбрать вкладку, откройте в Chrome {_receivers[port].url}')
        return _receivers[port]


def is_sharing(port=DEFAULT_PORT):
    receiver = _receivers.get(port)
    return receiver is not None and receiver.sharing


def close_receivers():
    with _receivers_lock:
        while _receivers:
            _receivers.popitem()[1].close()


def _find_chrome():
    if sys.platform != 'win32':
        return None
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(root, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe')
        except OSError:
            continue
        if path and os.path.exists(path.strip('"')):
            return path.strip('"')
    return None


def open_share_page(port=DEFAULT_PORT):
    """Открывает страницу выбора вкладки в Chrome, а если его нет, в браузере по умолчанию."""
    url = get_receiver(port).url
    chrome = _find_chrome()
    if chrome:
        subprocess.Popen([chrome, url], close_fds=True)
    else:
        webbrowser.open(url)
