# local_http.py
"""HTTP-сервер для метрик и страницы выбора вкладки."""
import socketserver
import sys
from http.server import ThreadingHTTPServer


class QuickHTTPServer(ThreadingHTTPServer):
    """
    Обычный ThreadingHTTPServer при запуске спрашивает у DNS имя компьютера,
    и в домашней сети это занимает больше десяти секунд. Здесь этого запроса нет.
    """
    daemon_threads = True
    allow_reuse_address = sys.platform != 'win32'  # в Windows занятый порт должен давать ошибку

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
