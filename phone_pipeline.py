# phone_pipeline.py
"""
Дисплей на телефоне: те же источники, что у платы, но кадры уходят в H.264 или JPEG.

H.264 передаёт только изменения, поэтому движение идёт плавнее. Графики меняются редко,
и для них остаётся JPEG: в нём чётче мелкий цветной текст.

Вкладку сжимает сам Chrome, обычно на видеокарте, а отсюда уходит готовый поток. Если Chrome не может
или нужна правка цвета, вкладка сжимается здесь, как окна и экран.
"""
import dataclasses
import io
import queue
import threading
import time

from browser_capture import DEFAULT_PORT as DEFAULT_BROWSER_PORT, get_receiver
from phone_server import STATUS_STOPPED, STATUS_STREAMING
from pipeline import StreamPipeline
from video_encoder import H264Encoder, is_available as video_available
from window_capture import fit_image

PHONE_TYPE = 'ANDROID'
DEFAULT_MAX_SIDE = 1280
DEFAULT_QUALITY = 85
MAX_IN_FLIGHT = 2        # больше кадров в пути дают задержку, меньше - простой
MAX_VIDEO_IN_FLIGHT = 4  # кадры видео маленькие, и ждать ответа на каждый дольше, чем передавать
VIDEO_SOURCES = ('BROWSER_TAB', 'WINDOW_CAPTURE', 'SCREEN_CAPTURE')
FLUSH_DELAY = 0.1        # некоторые декодеры держат последний кадр, пока не придёт следующий:
MAX_FLUSH_FRAMES = 8     # когда картинка замерла, проталкиваем его повторами по сотне байт
VIDEO_TIMEOUT = 4.0      # телефон на связи, но столько времени ничего не показал: декодер завис
SHARP_QUALITY = 95
SHARP_DELAY = 0.4        # когда картинка замерла, один раз досылаем её без заметных артефактов
PREVIEW_INTERVAL = 1.0   # поток из Chrome здесь не распаковываем, картинку для приложения берём отдельно
DIRECT_MAX_RATE = 6_000_000  # бит/с: в шумном Wi-Fi 2,4 ГГц больше дало бы паузы
DIRECT_TIMEOUT = 6.0     # за это время Chrome должен прислать начало потока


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
        self._video = False
        self._direct = False    # поток H.264 готовит Chrome
        self._channel_table = self._build_channel_table()

    def get_status(self):
        status = super().get_status()
        return dataclasses.replace(status, protocol='H.264' if self._video else 'JPEG') if status.protocol else status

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

    def _tab_receiver(self):
        return get_receiver(self.config.get('browser_capture_port', DEFAULT_BROWSER_PORT))

    def _direct_available(self):
        if (self.config['image_source_mode'] != 'BROWSER_TAB' or self._channel_table
                or str(self.config.get('phone_codec', 'auto')).lower() != 'auto'):
            return False
        try:
            return self._tab_receiver().video_ready
        except OSError:
            return False  # порт занят, об этом скажет подготовка источника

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
        video = connection.video
        self._direct = video and self._direct_available()
        self.config = {**self.config, 'target_width': width, 'target_height': height,
                       'generator_target_interval_sec': PREVIEW_INTERVAL if self._direct else 1.0 / target_fps}
        self._connection = connection
        self._video = self._direct or (
            video and video_available() and self.config['image_source_mode'] in VIDEO_SOURCES
            and str(self.config.get('phone_codec', 'auto')).lower() != 'jpeg')
        self.pipeline_internal_stop_event.clear()
        if self._pending_config is not None:
            return
        try:
            if not self._initialize_generator_instance():
                self._error = 'Источник изображения не запустился, подробности в журнале'
                self.pipeline_internal_stop_event.wait(2.0)
                return
            self._error = None
            codec = 'H.264 из Chrome' if self._direct else 'H.264' if self._video else 'JPEG'
            self._log(f'Телефон {connection.address} подключён, кадр {width}x{height}, {codec}.')
            self._client_address = connection.address
            self.metrics['reconnections_total'].labels(pipeline_name=self.name).inc()
            connection.send_status(STATUS_STREAMING)
            self._generator_thread = threading.Thread(target=self._generator_loop, daemon=True, name=f'{self.name}_Gen')
            self._consumer_thread = threading.Thread(target=self._direct_loop if self._direct else self._consumer_loop, daemon=True, name=f'{self.name}_Con')
            self._generator_thread.start()
            self._consumer_thread.start()
            while (self._consumer_thread.is_alive() and not self.global_server_stop_event.is_set()
                   and not connection.closed and connection.screen_size == screen_size
                   and connection.video == video and self._direct == (video and self._direct_available())):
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

    def _direct_loop(self):
        """Пересылает телефону поток H.264, который сжимает страница с вкладкой."""
        size = self.config['target_width'], self.config['target_height']
        alignment = self.config.get('crop_alignment', 'left')  # как у TabCapture
        quality = min(95, max(30, self.config.get('jpeg_quality', DEFAULT_QUALITY)))
        fps = max(1.0, self.config.get('target_fps', 20.0))
        connection = self._connection
        receiver = self._tab_receiver()
        video = receiver.open_video(size, alignment, fps, round(41 - quality / 5), DIRECT_MAX_RATE)
        deadline = time.perf_counter() + DIRECT_TIMEOUT
        started = False
        repeats = 0
        still = None            # чёткий кадр ждёт, пока телефон покажет всё видео: иначе оно ляжет поверх
        blocked_since = None
        stopped = (self.pipeline_internal_stop_event, self.global_server_stop_event)
        try:
            connection.start_video(size)
            while not any(event.is_set() for event in stopped) and not connection.closed:
                if not started and video.error is None and time.perf_counter() > deadline:
                    video.error = 'нет кадров'
                if video.error is not None:
                    self._log(f'Chrome не смог сжать видео ({video.error}), сжимаем сами.', 'WARN')
                    break
                try:
                    self._last_sent_image = self.frames_queue.get_nowait()
                except queue.Empty:
                    pass
                if not connection.wait_until_shown(MAX_VIDEO_IN_FLIGHT, 0.2):
                    blocked_since = blocked_since or time.perf_counter()
                    if time.perf_counter() - blocked_since > VIDEO_TIMEOUT:
                        connection.drop_video('видео не показывается')
                        break
                    continue
                blocked_since = None
                if still and connection.settled(repeats, 0.1):
                    self._send_image(still, SHARP_QUALITY, time.perf_counter())
                    still = None
                try:
                    kind, data = video.get(0.05 if still else 0.2)
                except queue.Empty:
                    continue
                if kind == 'still':
                    still = data if data.size == size else fit_image(data, size, alignment)
                    continue
                still = None
                if not started:
                    started = True
                    self._log('Видео сжимает Chrome ' + ('на видеокарте.' if video.hardware else 'на процессоре.'))
                repeats = repeats + 1 if kind == 'repeat' else 0
                connection.send_frame(data, video=True)
                if kind == 'frame':
                    self._sent_frames.append((time.perf_counter(), len(data)))
                    self.metrics['frames_processed_total'].labels(pipeline_name=self.name).inc()
                    self.metrics['packet_size_bytes'].labels(pipeline_name=self.name).observe(len(data))
        except OSError:
            self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
        finally:
            receiver.close_video(video)

    def _consumer_loop(self):
        size = self.config['target_width'], self.config['target_height']
        alignment = self.config.get('crop_alignment', 'center')
        quality = min(95, max(30, self.config.get('jpeg_quality', DEFAULT_QUALITY)))
        encoder = None
        if self._video:
            try:
                encoder = H264Encoder(size, quality, max(1.0, self.config.get('target_fps', 20.0)))
                self._connection.start_video(size)
            except OSError:
                return
            except Exception as error:
                self._connection.drop_video(f'кодер H.264 не запустился ({error})')
                return
        shown = None            # пиксели кадра, который сейчас на телефоне
        sharp = True
        changed_at = 0.0
        repeats = 0             # сколько раз повторили замерший кадр видео
        blocked_since = None
        stopped = (self.pipeline_internal_stop_event, self.global_server_stop_event)
        while not any(event.is_set() for event in stopped) and not self._connection.closed:
            if not self._connection.wait_until_shown(MAX_VIDEO_IN_FLIGHT if encoder else MAX_IN_FLIGHT, 0.2):
                blocked_since = blocked_since or time.perf_counter()
                if encoder and time.perf_counter() - blocked_since > VIDEO_TIMEOUT:
                    self._connection.drop_video('видео не показывается')
                    break
                continue
            blocked_since = None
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
                    sharp, changed_at = encoder is None and quality >= SHARP_QUALITY, now
                    self._send_image(frame, quality, now, encoder)
                    shown = pixels
                    repeats = 0
                elif (encoder and not sharp and now - changed_at >= FLUSH_DELAY and repeats < MAX_FLUSH_FRAMES
                      and not self._connection.settled(repeats, 0)):
                    repeats += 1
                    self._connection.send_frame(encoder.encode(self._adjust_colors(frame)), video=True)
                elif (not sharp and now - changed_at >= SHARP_DELAY
                      and self._connection.settled(repeats, 0.1)):  # иначе поверх ляжет запоздавший кадр видео
                    sharp = True
                    self._send_image(frame, SHARP_QUALITY, now)
                self.metrics['frames_processed_total'].labels(pipeline_name=self.name).inc()
            except OSError:
                self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
                break
            except Exception as error:
                self._log(f'Ошибка отправки кадра: {error}', 'ERROR')
                break

    def _adjust_colors(self, frame):
        return frame.point(self._channel_table) if self._channel_table else frame

    def _send_image(self, frame, quality, started, encoder=None):
        image = self._adjust_colors(frame)
        if encoder:
            data = encoder.encode(image)
        else:
            buffer = io.BytesIO()
            image.save(buffer, 'JPEG', quality=quality, subsampling=0)
            data = buffer.getvalue()
        self._connection.send_frame(data, video=encoder is not None)
        self._last_sent_image = frame
        finished = time.perf_counter()
        self._sent_frames.append((finished, len(data)))
        self.metrics['packet_size_bytes'].labels(pipeline_name=self.name).observe(len(data))
        self.metrics['frame_processing_time'].labels(
            stage='full_consumer_loop_thread', pipeline_name=self.name).observe(finished - started)
