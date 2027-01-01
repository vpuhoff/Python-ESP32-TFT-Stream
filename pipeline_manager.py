# pipeline_manager.py
"""
Управление пайплайнами для приложения: запуск, остановка, смена настроек на ходу.

Дисплеи адресуются номером в списке pipelines из config.yaml. Дисплеем может быть
плата ESP32 или телефон на Android (type: "ANDROID").
"""
import threading

from prometheus_client import MetricsHandler

import browser_capture
from config_loader import get_app_config
from config_store import ConfigStore
from event_log import EVENT_LOG
from local_http import QuickHTTPServer
from metrics import ALL_METRICS
from phone_pipeline import PHONE_TYPE, PhonePipeline, is_phone, stream_size
from phone_server import DEFAULT_PORT as DEFAULT_PHONE_PORT, PhoneServer
from pipeline import StreamPipeline
from window_capture import WindowFinder, hide_window, show_window

SOURCE_NAME = 'Сервер'
DEFAULT_EXPORTER_PORT = 8000


def create_pipeline(config, stop_event, phones):
    if is_phone(config):
        return PhonePipeline(config, stop_event, ALL_METRICS, phones)
    return StreamPipeline(config, stop_event, ALL_METRICS)


class PipelineManager:
    def __init__(self, config_path):
        self._store = ConfigStore(config_path)
        self._pipelines = {}
        self._lock = threading.RLock()
        self._exporter = None
        self.exporter_error = None
        self._window_finders = {}  # номер дисплея -> (настройки окна, WindowFinder)
        self._phones = None
        self.phones_error = None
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

    def start_all(self):
        self.start_phones()
        for index in range(len(self.configs)):
            self.start(index)

    def start(self, index=0):
        with self._lock:
            if self.is_running(index):
                return
            self.stop(index)
            if is_phone(self.configs[index]) and not self._phones:
                return
            pipeline = create_pipeline(self.configs[index], threading.Event(), self._phones)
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

    def display_size(self, index=0):
        """Размер картинки; у телефона он меняется при повороте."""
        pipeline = self._pipelines.get(index)
        config = pipeline.config if pipeline else self.configs[index]
        return config['target_width'], config['target_height']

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

    # --- Окно на другом рабочем столе ---

    def window_handle(self, index=0):
        """Окно, выбранное для дисплея, или None, если его сейчас нет."""
        pipeline = self._pipelines.get(index)
        handle = pipeline.captured_window() if pipeline else None
        if handle is not None:
            return handle
        config = self.configs[index]
        key = config.get('window_title'), config.get('window_process'), config.get('window_handle')
        if self._window_finders.get(index, (None,))[0] != key:
            self._window_finders[index] = key, WindowFinder(*key, interval=2.0)
        return self._window_finders[index][1].find()

    def set_window_hidden(self, hidden, index=0):
        """Убирает окно с экрана на отдельный рабочий стол или возвращает обратно."""
        handle = self.window_handle(index)
        if handle is None:
            raise OSError('окно не найдено')
        (hide_window if hidden else show_window)(handle)

    # --- Телефоны ---

    def start_phones(self):
        port = self.global_settings.get('phone_port', DEFAULT_PHONE_PORT)
        if self._phones or not port:
            return
        try:
            self._phones = PhoneServer(port, self._is_known_phone)
            self.phones_error = None
        except OSError as error:
            self.phones_error = f'Порт {port} занят'
            EVENT_LOG.add('ERROR', SOURCE_NAME, f'Телефоны не смогут подключиться, порт {port} недоступен: {error}')

    def _is_known_phone(self, identifier):
        return any(config.get('phone_id') == identifier for config in self.configs)

    def pending_phones(self):
        return self._phones.pending() if self._phones else []

    def approve_phone(self, connection):
        """Разрешает телефон и добавляет его дисплеем. Возвращает номер дисплея."""
        with self._lock:
            if not self._is_known_phone(connection.id):
                width, height = stream_size(connection.screen_size, 1280)
                self._store.add_pipeline({
                    'name': connection.name, 'type': PHONE_TYPE, 'phone_id': connection.id,
                    'target_width': width, 'target_height': height,
                    'image_source_mode': 'CPU_MONITOR', 'crop_alignment': 'center', 'target_fps': 20,
                })
                self.reload_config()
            index = next(i for i, config in enumerate(self.configs) if config.get('phone_id') == connection.id)
            self.start(index)
            return index

    def reject_phone(self, connection):
        if self._phones:
            self._phones.reject(connection.id)

    def remove_phone(self, index):
        """Забывает телефон: для нового подключения снова понадобится разрешение."""
        with self._lock:
            identifier = self.configs[index]['phone_id']
            self._store.remove_pipeline(index)
            self.stop(index)
            self._pipelines = {i - (i > index): pipeline for i, pipeline in self._pipelines.items()}
            if self._phones:
                self._phones.reject(identifier)
            self.reload_config()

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
        if self._phones:
            self._phones.close()
            self._phones = None
        browser_capture.close_receivers()
