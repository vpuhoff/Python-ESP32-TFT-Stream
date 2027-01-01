# phone_pipeline.py
"""Дисплей на телефоне: те же источники, что у платы, но кадры уходят в JPEG."""
import dataclasses
import io
import queue
import threading
import time

from phone_server import STATUS_STOPPED, STATUS_STREAMING
from pipeline import StreamPipeline
from window_capture import fit_image

PHONE_TYPE = 'ANDROID'
DEFAULT_MAX_SIDE = 1280
DEFAULT_QUALITY = 85
MAX_IN_FLIGHT = 2        # больше кадров в пути дают задержку, меньше - простой
SHARP_QUALITY = 95
SHARP_DELAY = 0.4        # когда картинка замерла, один раз досылаем её без заметных артефактов


def is_phone(config):
    return config.get('type') == PHONE_TYPE


def stream_size(screen_size, max_side):
    """Размер кадра с пропорциями экрана телефона, чётный по обеим сторонам."""
    scale = min(1.0, max_side / max(screen_size))
    return tuple(max(2, round(side * scale / 2) * 2) for side in screen_size)


class PhonePipeline(StreamPipeline):
    def __init__(self, config, stop_event, metrics, phones):
        super().__init__(config, stop_event, metrics)
        self._phones = phones
        self._connection = None
        self._channel_table = self._build_channel_table()

    def get_status(self):
        status = super().get_status()
        return dataclasses.replace(status, protocol='JPEG') if status.protocol else status

    def _apply_pending_config(self):
        super()._apply_pending_config()
        self._channel_table = self._build_channel_table()

    def _build_channel_table(self):
        """Таблица гаммы и баланса белого или None, если цвета менять не нужно."""
        gamma = self.config.get('gamma', 1.0)
        balance = self.config.get('wb_scale', (1.0, 1.0, 1.0))
        if gamma == 1.0 and tuple(balance) == (1.0, 1.0, 1.0):
            return None
        return [min(255, max(0, round((value / 255) ** gamma * scale * 255)))
                for scale in balance for value in range(256)]

    def _listening_loop(self):
        self._log('Ждём телефон.')
        while not self.global_server_stop_event.is_set():
            self._apply_pending_config()
            connection = self._phones.connection(self.config['phone_id'])
            if connection is None:
                self.global_server_stop_event.wait(0.2)
                continue
            try:
                self._run_session(connection)
            except Exception as error:
                self._log(f'Неожиданная ошибка: {error}', 'ERROR')
                import traceback
                traceback.print_exc()
                self.global_server_stop_event.wait(1.0)
        connection = self._phones.connection(self.config['phone_id'])
        if connection:
            connection.send_status(STATUS_STOPPED)
        self._log('Управляющий поток (менеджер пайплайна) полностью остановлен.')

    def _run_session(self, connection):
        """Показывает картинку, пока телефон на связи, а настройки и размер экрана не изменились."""
        screen_size = connection.screen_size
        width, height = stream_size(screen_size, self.config.get('phone_max_side', DEFAULT_MAX_SIDE))
        target_fps = max(1.0, self.config.get('target_fps', 20.0))
        self.config = {**self.config, 'target_width': width, 'target_height': height,
                       'generator_target_interval_sec': 1.0 / target_fps}
        self._connection = connection
        self.pipeline_internal_stop_event.clear()
        if self._pending_config is not None:
            return
        try:
            if not self._initialize_generator_instance():
                self._error = 'Источник изображения не запустился, подробности в журнале'
                self.pipeline_internal_stop_event.wait(2.0)
                return
            self._error = None
            self._log(f'Телефон {connection.address} подключён, кадр {width}x{height}.')
            self._client_address = connection.address
            self.metrics['reconnections_total'].labels(pipeline_name=self.name).inc()
            connection.send_status(STATUS_STREAMING)
            self._generator_thread = threading.Thread(target=self._generator_loop, daemon=True, name=f'{self.name}_Gen')
            self._consumer_thread = threading.Thread(target=self._consumer_loop, daemon=True, name=f'{self.name}_Con')
            self._generator_thread.start()
            self._consumer_thread.start()
            while (self._consumer_thread.is_alive() and not self.global_server_stop_event.is_set()
                   and not connection.closed and connection.screen_size == screen_size):
                self._consumer_thread.join(timeout=0.1)
        finally:
            self._cleanup_active_session()
            self._connection = None

    def _latest_frame(self, timeout):
        """Самый свежий кадр из очереди; устаревшие пропускаем, чтобы не копилась задержка."""
        frame = self.frames_queue.get(timeout=timeout)
        while True:
            try:
                frame = self.frames_queue.get_nowait()
            except queue.Empty:
                return frame

    def _consumer_loop(self):
        size = self.config['target_width'], self.config['target_height']
        alignment = self.config.get('crop_alignment', 'center')
        quality = min(95, max(30, self.config.get('jpeg_quality', DEFAULT_QUALITY)))
        shown = None            # пиксели кадра, который сейчас на телефоне
        sharp = True
        changed_at = 0.0
        stopped = (self.pipeline_internal_stop_event, self.global_server_stop_event)
        while not any(event.is_set() for event in stopped) and not self._connection.closed:
            if not self._connection.wait_until_shown(MAX_IN_FLIGHT, 0.2):
                continue
            try:
                frame = self._latest_frame(0.1)
            except queue.Empty:
                continue
            try:
                if frame.size != size:
                    frame = fit_image(frame, size, alignment)
                pixels = frame.tobytes()
                now = time.perf_counter()
                if pixels != shown:
                    sharp, changed_at = quality >= SHARP_QUALITY, now
                    self._send_image(frame, quality, now)
                    shown = pixels
                elif not sharp and now - changed_at >= SHARP_DELAY:
                    sharp = True
                    self._send_image(frame, SHARP_QUALITY, now)
                self.metrics['frames_processed_total'].labels(pipeline_name=self.name).inc()
            except OSError:
                self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
                break
            except Exception as error:
                self._log(f'Ошибка отправки кадра: {error}', 'ERROR')
                break

    def _send_image(self, frame, quality, started):
        image = frame.point(self._channel_table) if self._channel_table else frame
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=quality, subsampling=0)
        data = buffer.getvalue()
        self._connection.send_frame(data)
        self._last_sent_image = frame
        finished = time.perf_counter()
        self._sent_frames.append((finished, len(data)))
        self.metrics['packet_size_bytes'].labels(pipeline_name=self.name).observe(len(data))
        self.metrics['frame_processing_time'].labels(
            stage='full_consumer_loop_thread', pipeline_name=self.name).observe(finished - started)
