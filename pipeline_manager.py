# pipeline_manager.py
"""
Управление пайплайнами для приложения: запуск, остановка, смена настроек на ходу.

Дисплеи адресуются номером в списке pipelines из config.yaml. Приложение пока
показывает только первый, но сам менеджер работает с любым количеством.
"""
import threading

from prometheus_client import MetricsHandler

import browser_capture
from config_loader import get_app_config
from config_store import ConfigStore
from event_log import EVENT_LOG
from local_http import QuickHTTPServer
from metrics import ALL_METRICS
from pipeline import StreamPipeline

SOURCE_NAME = 'Сервер'
DEFAULT_EXPORTER_PORT = 8000


class PipelineManager:
    def __init__(self, config_path):
        self._store = ConfigStore(config_path)
        self._pipelines = {}
        self._lock = threading.RLock()
        self._exporter = None
        self.exporter_error = None
        self.global_settings = {}
        self.configs = []
        self.reload_config()

    @property
    def config_path(self):
        return self._store.path

    @property
    def exporter_port(self):
        return self.global_settings.get('prometheus_exporter_port', DEFAULT_EXPORTER_PORT)

    @property
    def exporter_active(self):
        return self._exporter is not None

    def reload_config(self):
        self.global_settings, self.configs = get_app_config(self.config_path)

    # --- Пайплайны ---

    def start(self, index=0):
        with self._lock:
            if self.is_running(index):
                return
            self.stop(index)
            pipeline = StreamPipeline(self.configs[index], threading.Event(), ALL_METRICS)
            self._pipelines[index] = pipeline
            pipeline.start_pipeline_manager()

    def stop(self, index=0):
        with self._lock:
            pipeline = self._pipelines.pop(index, None)
            if pipeline:
                pipeline.global_server_stop_event.set()
                pipeline.stop_pipeline_manager()
                pipeline.join_manager_thread(timeout=7)

    def is_running(self, index=0):
        pipeline = self._pipelines.get(index)
        return bool(pipeline and pipeline.manager_thread and pipeline.manager_thread.is_alive())

    def status(self, index=0):
        """Состояние дисплея или None, если он остановлен."""
        pipeline = self._pipelines.get(index)
        return pipeline.get_status() if pipeline else None

    def preview(self, index=0):
        """Копия кадра, который сейчас на экране платы, или None."""
        pipeline = self._pipelines.get(index)
        return pipeline.get_preview() if pipeline else None

    def update_display(self, values, index=0, window_handle=None):
        """
        Сохраняет изменённые настройки дисплея и применяет их.
        window_handle уточняет, какое из окон с одинаковым заголовком выбрано; в файл не пишется.
        """
        with self._lock:
            current = self.configs[index]
            changed = {key: value for key, value in values.items()
                       if key not in current or current[key] != value}
            if changed:
                self._store.set_pipeline_values(index, changed)
                self.reload_config()
            elif window_handle is None:
                return
            if window_handle is not None:
                self.configs[index]['window_handle'] = window_handle
            elif 'window_handle' in current and not {'window_title', 'window_process'} & changed.keys():
                self.configs[index]['window_handle'] = current['window_handle']

            pipeline = self._pipelines.get(index)
            if not pipeline:
                return
            if 'esp32_port' in changed or not self.is_running(index):
                self.stop(index)
                self.start(index)
            else:
                pipeline.reconfigure(self.configs[index])

    # --- Вкладка браузера ---

    def _browser_port(self, index):
        return self.configs[index].get('browser_capture_port', browser_capture.DEFAULT_PORT)

    def open_share_page(self, index=0):
        """Открывает в Chrome страницу, на которой выбирают вкладку."""
        browser_capture.open_share_page(self._browser_port(index))

    def is_tab_shared(self, index=0):
        return browser_capture.is_sharing(self._browser_port(index))

    # --- Экспорт метрик ---

    def start_exporter(self):
        self.stop_exporter()
        self.exporter_error = None
        port = self.exporter_port
        if not port:
            return
        try:
            server = QuickHTTPServer(('', port), MetricsHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True, name='MetricsServer')
            thread.start()
            self._exporter = (server, thread)
            EVENT_LOG.add('INFO', SOURCE_NAME, f"Метрики доступны на порту {port}")
        except OSError as error:
            self.exporter_error = str(error)
            EVENT_LOG.add('ERROR', SOURCE_NAME, f"Не удалось открыть порт метрик {port}: {error}")

    def stop_exporter(self):
        if self._exporter:
            server, thread = self._exporter
            self._exporter = None
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def set_exporter_port(self, port):
        if port != self.exporter_port:
            self._store.set_global_values({'prometheus_exporter_port': port})
            self.global_settings['prometheus_exporter_port'] = port
            self.start_exporter()

    def shutdown(self):
        for index in list(self._pipelines):
            self.stop(index)
        self.stop_exporter()
        browser_capture.close_receivers()
