# pipeline.py
import socket
import sys
import threading
import queue
import time
from PIL import Image, ImageDraw # ImageDraw для заглушки при ошибке
import struct
import numpy as np
from collections import deque
from dataclasses import dataclass
import mss # Для SCREEN_CAPTURE


# Импорт ваших генераторов
# Убедитесь, что эти файлы находятся в том же каталоге или доступны через PYTHONPATH
from bios_drawer import draw_bios_on_image
from cpu_monitor_generator import CpuMonitorGenerator
from prometheus_monitor_generator import PrometheusMonitorGenerator
from window_capture import WindowScreenshotter
from browser_capture import DEFAULT_PORT as DEFAULT_BROWSER_PORT, TabCapture, get_receiver
from udp_transport import UdpFrameSender
from event_log import EVENT_LOG

# from graphics_engine import MonitorGraphicsEngine # Если используется напрямую

def _build_bayer_matrix(order):
    """Возвращает матрицу Байера 2^order x 2^order со значениями от 0 до 4^order - 1."""
    matrix = np.zeros((1, 1), dtype=np.int32)
    for _ in range(order):
        matrix = np.block([[4 * matrix, 4 * matrix + 2],
                           [4 * matrix + 3, 4 * matrix + 1]])
    return matrix


# Пороги упорядоченного дизеринга 8x8, строго внутри (0, 1)
_BAYER_8X8 = ((_build_bayer_matrix(3) + 0.5) / 64.0).astype(np.float32)
# Максимальные уровни каналов R, G, B в RGB565
_RGB565_MAX_LEVELS = np.array([31, 63, 31], dtype=np.float32)


@dataclass(frozen=True)
class PipelineStatus:
    state: str              # 'waiting', 'connected' или 'error'
    error: str | None
    client_address: str | None
    protocol: str | None    # 'UDP' или 'TCP'
    fps: float              # кадров с изменениями в секунду, реально отправленных на плату
    bytes_per_second: float


class StreamPipeline:
    """
    Управляет одним потоковым пайплайном: прослушивание порта, генерация кадров,
    обработка и отправка клиенту.
    """
    def __init__(self, device_config, global_server_stop_event, prometheus_metrics_objects):
        self.config = device_config
        self.name = self.config.get('name', 'UnnamedPipeline')
        self.port = self.config.get('esp32_port') # У телефона своего порта нет
        self.global_server_stop_event = global_server_stop_event
        self.metrics = prometheus_metrics_objects # Словарь с объектами метрик Prometheus

        self.frames_queue = queue.Queue(maxsize=self.config.get('frames_queue_max_size', 5))
        self.pipeline_internal_stop_event = threading.Event() # Для остановки генератора/потребителя этого пайплайна

        self.server_socket = None # Серверный сокет для прослушивания
        self.client_connection = None # Активное соединение с клиентом
        self._udp_sender = None # Отправка кадров по UDP, если её поддерживает прошивка
        self.manager_thread = None # Поток, в котором выполняется _listening_loop

        self._generator_thread = None # Поток для _generator_loop
        self._consumer_thread = None  # Поток для _consumer_loop
        self._generator_instance = None # Экземпляр генератора (CpuMonitorGenerator, etc.)
        self._sct_instance_local_to_generator_thread = None # Экземпляр mss.mss(), создаваемый в потоке генератора

        # Состояние для потребителя, сбрасывается для каждой новой сессии клиента
        self._last_sent_image = None # То, что сейчас реально показано на экране клиента
        self._current_dynamic_threshold = self.config.get('min_dirty_rect_threshold', 10)
        self._frame_processing_times_history = deque(maxlen=self.config.get('fps_history_size', 10))

        self._color_lut = self._build_color_lut()

        # Состояние для приложения
        self._pending_config = None # Новые настройки, применяются между сессиями клиента
        self._error = None
        self._client_address = None
        self._sent_frames = deque(maxlen=200) # (время, байты) отправленных кадров

        self._log(f"Экземпляр Pipeline создан для порта {self.port}.", "DEBUG")

    def _log(self, message, level="INFO"):
        """Логирование сообщений с именем пайплайна."""
        print(f"[{level}][{self.name}] {message}")
        EVENT_LOG.add(level, self.name, message)

    def get_status(self) -> PipelineStatus:
        """Текущее состояние; можно вызывать из любого потока."""
        window = 3.0
        now = time.perf_counter()
        recent = [size for sent_at, size in list(self._sent_frames) if now - sent_at <= window]
        connected = self._client_address is not None
        state = 'error' if self._error else 'connected' if connected else 'waiting'
        protocol = ('UDP' if self._udp_sender else 'TCP') if connected else None
        return PipelineStatus(state, self._error, self._client_address, protocol,
                              len(recent) / window, sum(recent) / window)

    def get_preview(self) -> Image.Image | None:
        """Копия кадра, который сейчас на экране клиента."""
        image = self._last_sent_image
        return image.copy() if image is not None else None

    def captured_window(self):
        """Окно, которое сейчас захватывается, или None."""
        return getattr(self._generator_instance, 'handle', None)

    def reconfigure(self, config):
        """
        Применяет новые настройки (кроме порта) без перезапуска сервера:
        текущая сессия завершается, и плата сразу подключается снова.
        """
        self._pending_config = config
        self.pipeline_internal_stop_event.set()

    def _apply_pending_config(self):
        config, self._pending_config = self._pending_config, None
        if config is None:
            return
        self.config = config
        self.name = config.get('name', 'UnnamedPipeline')
        self._frame_processing_times_history = deque(maxlen=config.get('fps_history_size', 10))
        self._color_lut = self._build_color_lut()
        self._error = None
        self._log("Настройки применены.")

    def _initialize_generator_instance(self):
        """Инициализирует или переинициализирует конкретный генератор изображений."""
        self._log("Инициализация настроек для генератора...", "DEBUG")
        source_mode = self.config['image_source_mode']
        generator_canvas_resolution = (self.config['target_width'], self.config['target_height'])
        # Размеры шрифтов в настройках рассчитаны на экран 320x240
        font_scale = max(1.0, min(generator_canvas_resolution[0] / 320, generator_canvas_resolution[1] / 240))

        # Очистка предыдущих экземпляров (важно при переподключении клиента)
        if self._generator_instance and hasattr(self._generator_instance, 'stop'):
            try: self._generator_instance.stop()
            except Exception as e: self._log(f"Ошибка при остановке предыдущего генератора: {e}", "WARN")
        # _sct_instance_local_to_generator_thread будет очищен в конце _generator_loop
        self._generator_instance = None


        try:
            if source_mode == "CPU_MONITOR":
                self._generator_instance = CpuMonitorGenerator(
                    resolution=generator_canvas_resolution,
                    history_length=self.config.get('cpu_monitor_history_length', 60),
                    update_interval=self.config.get('cpu_monitor_update_interval', 0.5),
                    font_path=self.config.get('cpu_monitor_font_path', self.config.get('font_path', "arial.ttf"))
                )
            elif source_mode == "PROMETHEUS_MONITOR":
                self._generator_instance = PrometheusMonitorGenerator(
                    prometheus_url=self.config.get('prometheus_url', "http://127.0.0.1:9090/"),
                    resolution=generator_canvas_resolution,
                    font_path=self.config.get('prometheus_font_path', self.config.get('font_path', "arial.ttf")),
                    colors=self.config.get('prometheus_colors'),
                    metric_config=self.config.get('prometheus_metric_config'),
                    grid_layout=self.config.get('prometheus_grid_layout'),
                    history_length=self.config.get('prometheus_history_length', 120),
                    update_interval=self.config.get('prometheus_update_interval', 1.0),
                    # Передача размеров шрифтов из конфига, которые вызывают ошибку:
                    title_font_size=round(self.config.get('prometheus_title_font_size', 18) * font_scale),
                    value_font_size=round(self.config.get('prometheus_value_font_size', 36) * font_scale),
                    unit_font_size=round(self.config.get('prometheus_unit_font_size', 20) * font_scale),
                )
            elif source_mode == "WINDOW_CAPTURE":
                self._generator_instance = WindowScreenshotter(
                    window_title=self.config.get('window_title'),
                    crop_alignment=self.config.get('crop_alignment', 'left'),
                    window_process=self.config.get('window_process'),
                    fallback_to_desktop=self.config.get('window_fallback_to_desktop', True),
                    window_handle=self.config.get('window_handle'),
                    resolution=generator_canvas_resolution,
                    interval=self.config.get('generator_target_interval_sec', 0.05),
                    log=self._log
                )
            elif source_mode == "BROWSER_TAB":
                self._generator_instance = TabCapture(
                    get_receiver(self.config.get('browser_capture_port', DEFAULT_BROWSER_PORT)),
                    crop_alignment=self.config.get('crop_alignment', 'left'),
                    resolution=generator_canvas_resolution,
                    interval=self.config.get('generator_target_interval_sec', 0.05)
                )
            elif source_mode == "SCREEN_CAPTURE":
                capture_region = self.config.get('capture_region')
                if not capture_region:
                    self._log("capture_region не указан для режима SCREEN_CAPTURE!", "ERROR")
                    return False
                # Экземпляр mss.mss() будет создан в _generator_loop
            elif source_mode == "BIOS":
                pass # Для BIOS не нужен отдельный долгоживущий экземпляр генератора
            else:
                self._log(f"Неподдерживаемый image_source_mode: {source_mode}", "ERROR")
                return False
            self._log(f"Настройки для генератора '{source_mode}' успешно подготовлены.", "DEBUG")
            return True
        except Exception as e:
            self._log(f"КРИТИЧЕСКАЯ ОШИБКА подготовки генератора для '{source_mode}': {e}", "ERROR")
            import traceback
            traceback.print_exc()
            return False

    def _build_color_lut(self) -> np.ndarray:
        """
        Строит таблицу 256x3: значение канала -> дробный уровень RGB565 после гаммы и баланса белого.
        Дробная часть сохраняется, чтобы дизеринг мог передать промежуточные оттенки.
        """
        gamma = self.config.get('gamma', 1.0)
        wb_scale = self.config.get('wb_scale', (1.0, 1.0, 1.0))
        if not (isinstance(wb_scale, (list, tuple)) and len(wb_scale) == 3):
            self._log(f"Некорректный формат wb_scale: {wb_scale}. Используется (1.0, 1.0, 1.0).", "WARN")
            wb_scale = (1.0, 1.0, 1.0)

        values = np.power(np.arange(256) / 255.0, gamma)[:, None] * np.array(wb_scale, dtype=np.float64)
        return (np.clip(values, 0.0, 1.0) * _RGB565_MAX_LEVELS).astype(np.float32)

    def _image_to_rgb565(self, img: Image.Image) -> np.ndarray:
        """
        Преобразует кадр целиком в массив RGB565 (big-endian) с упорядоченным дизерингом.
        Узор привязан к координатам экрана, поэтому неподвижные пиксели не мерцают,
        а на границах чанков нет швов.
        """
        stage_start_time = time.monotonic()
        pixels = np.asarray(img if img.mode == 'RGB' else img.convert('RGB'))
        height, width = pixels.shape[:2]
        levels = np.empty(pixels.shape, dtype=np.float32)
        for channel in range(3):
            levels[:, :, channel] = self._color_lut[:, channel][pixels[:, :, channel]]
        self.metrics['frame_processing_time'].labels(stage='color_correction', pipeline_name=self.name).observe(time.monotonic() - stage_start_time)

        stage_start_time = time.monotonic()
        thresholds = np.tile(_BAYER_8X8, (height // 8 + 1, width // 8 + 1))[:height, :width]
        quantized = (levels + thresholds[:, :, None]).astype(np.uint16)
        rgb565 = (quantized[:, :, 0] << 11) | (quantized[:, :, 1] << 5) | quantized[:, :, 2]
        self.metrics['frame_processing_time'].labels(stage='rgb565_conversion', pipeline_name=self.name).observe(time.monotonic() - stage_start_time)
        return rgb565.astype('>u2')

    def _find_dirty_rects(self, img_prev: Image.Image | None, img_curr: Image.Image, threshold):
        """Находит измененные прямоугольники между двумя изображениями."""
        diff_start_time = time.monotonic()
        
        current_img_rgb = img_curr.convert('RGB') if img_curr.mode != 'RGB' else img_curr

        if img_prev is None or img_prev.size != current_img_rgb.size:
            self.metrics['frame_processing_time'].labels(stage='diff_calculation', pipeline_name=self.name).observe(time.monotonic() - diff_start_time)
            yield (0, 0, current_img_rgb.width, current_img_rgb.height)
            return

        img_prev_rgb = img_prev.convert('RGB') if img_prev.mode != 'RGB' else img_prev
        
        arr_prev = np.array(img_prev_rgb, dtype=np.int16)
        arr_curr = np.array(current_img_rgb, dtype=np.int16)

        if arr_prev.shape != arr_curr.shape:
            self._log(f"Расхождение в размерах массивов при поиске dirty_rects: prev{arr_prev.shape}, curr{arr_curr.shape}. Отправка полного кадра.", "WARN")
            self.metrics['frame_processing_time'].labels(stage='diff_calculation', pipeline_name=self.name).observe(time.monotonic() - diff_start_time)
            yield (0, 0, current_img_rgb.width, current_img_rgb.height)
            return

        abs_diff_arr = np.sum(np.abs(arr_curr - arr_prev), axis=2)
        changed_pixels_mask = abs_diff_arr > threshold
        
        changed_y_coords, changed_x_coords = np.where(changed_pixels_mask)

        if changed_y_coords.size > 0:
            min_x = int(np.min(changed_x_coords))
            max_x = int(np.max(changed_x_coords))
            min_y = int(np.min(changed_y_coords))
            max_y = int(np.max(changed_y_coords))
            rect_w = max_x - min_x + 1
            rect_h = max_y - min_y + 1
            yield (min_x, min_y, rect_w, rect_h)
        
        self.metrics['frame_processing_time'].labels(stage='diff_calculation', pipeline_name=self.name).observe(time.monotonic() - diff_start_time)

    def _pack_update_packet(self, x, y, w, h, data: bytes) -> bytes:
        """Упаковывает данные обновления в пакет с заголовком."""
        pack_start_time = time.monotonic()
        data_len = len(data)
        header = struct.pack('!HHHH I', x, y, w, h, data_len)
        packet = header + data
        self.metrics['frame_processing_time'].labels(stage='packet_packing', pipeline_name=self.name).observe(time.monotonic() - pack_start_time)
        self.metrics['packet_size_bytes'].labels(pipeline_name=self.name).observe(len(packet))
        return packet

    def _generator_loop(self):
        self._log("Поток генератора запускается.", "DEBUG")
        
        source_mode = self.config['image_source_mode']
        sct_instance_local = None # Локальный экземпляр mss для этого потока

        if source_mode == "SCREEN_CAPTURE":
            try:
                sct_instance_local = mss.mss()
                self._log("Экземпляр MSS (sct) успешно создан в потоке генератора.", "DEBUG")
                # Сохраняем ссылку, чтобы можно было закрыть в _cleanup_active_session, если поток аварийно завершится
                self._sct_instance_local_to_generator_thread = sct_instance_local
            except Exception as e:
                self._log(f"КРИТИЧЕСКАЯ ОШИБКА создания MSS в потоке генератора: {e}", "ERROR")
                self.pipeline_internal_stop_event.set() # Останавливаем пайплайн
                return 

        target_interval = self.config.get('generator_target_interval_sec', 0.05)
        low_water_mark = self.config.get('generator_low_water_mark', 2)
        next_frame_time = time.perf_counter()

        while not self.pipeline_internal_stop_event.is_set() and not self.global_server_stop_event.is_set():
            q_size = self.frames_queue.qsize()
            self.metrics['frames_queue_size'].labels(pipeline_name=self.name).observe(q_size)

            if q_size < low_water_mark:
                gen_start_time = time.monotonic()
                generated_image: Image.Image | None = None
                metric_stage_label = f"generate_{source_mode.lower()}"
                canvas_resolution = (self.config['target_width'], self.config['target_height'])

                try:
                    if source_mode == "SCREEN_CAPTURE":
                        if sct_instance_local:
                            capture_region = self.config['capture_region']
                            sct_img = sct_instance_local.grab(capture_region)
                            generated_image = Image.frombytes('RGB', (sct_img.width, sct_img.height), sct_img.rgb, 'raw', 'RGB')
                        else:
                            self._log("Экземпляр MSS (sct) не доступен в генераторе SCREEN_CAPTURE!", "ERROR")
                            self.pipeline_internal_stop_event.set(); break 
                    elif source_mode == "BIOS":
                        generated_image = Image.new('RGB', canvas_resolution)
                        draw_bios_on_image(generated_image) # TODO: Передать параметры шрифта/цветов из config если нужно
                    elif self._generator_instance: # CPU_MONITOR, PROMETHEUS_MONITOR, WINDOW_CAPTURE или BROWSER_TAB
                        if self._generator_instance.resolution != canvas_resolution and source_mode != "PROMETHEUS_MONITOR": # Prometheus может иметь свою логику разрешения
                             self._log(f"Разрешение генератора ({source_mode}) {self._generator_instance.resolution} не совпадает с целевым холстом {canvas_resolution}!", "WARN")
                        
                        bg_color_tuple = (0,0,0) # Default background
                        if hasattr(self._generator_instance, '_colors') and isinstance(self._generator_instance._colors, dict):
                            bg_color_conf = self._generator_instance._colors.get("background")
                            if isinstance(bg_color_conf, (list, tuple)) and len(bg_color_conf) == 3:
                                bg_color_tuple = tuple(bg_color_conf)

                        canvas = Image.new('RGB', self._generator_instance.resolution, color=bg_color_tuple)

                        if hasattr(self._generator_instance, 'draw_frame'):
                            self._generator_instance.draw_frame(canvas)
                        elif hasattr(self._generator_instance, 'generate_image_frame'):
                            self._generator_instance.generate_image_frame(canvas)
                        else:
                            self._log(f"У генератора {type(self._generator_instance)} нет ожидаемого метода отрисовки.", "ERROR")
                            self.pipeline_internal_stop_event.set(); break
                        generated_image = canvas
                    else:
                        self._log(f"Генератор для режима '{source_mode}' не инициализирован или недоступен.", "WARN")
                        generated_image = Image.new('RGB', canvas_resolution, color="red")
                        draw = ImageDraw.Draw(generated_image)
                        try: draw.text((10,10), f"Error: Gen {source_mode}", fill="white")
                        except: pass 
                        time.sleep(0.5)

                    if generated_image:
                        self.metrics['frame_processing_time'].labels(stage=metric_stage_label, pipeline_name=self.name).observe(time.monotonic() - gen_start_time)
                        self.frames_queue.put(generated_image, timeout=0.1)
                        self.metrics['frames_generated_total'].labels(pipeline_name=self.name).inc()

                except mss.exception.ScreenShotError as e:
                    self._log(f"Ошибка захвата экрана: {e}. Попытка переинициализации mss...", "WARN")
                    if sct_instance_local:
                        try: sct_instance_local.close()
                        except: pass
                    try:
                        sct_instance_local = mss.mss() # Попытка пересоздать
                        self._sct_instance_local_to_generator_thread = sct_instance_local
                        self._log("Экземпляр MSS (sct) пересоздан после ошибки.")
                    except Exception as e_reinit:
                        self._log(f"Не удалось пересоздать MSS после ошибки: {e_reinit}. Остановка генератора.", "ERROR")
                        self.pipeline_internal_stop_event.set(); break
                    time.sleep(1.0) # Пауза после переинициализации
                    continue
                except queue.Full:
                    pass 
                except Exception as e:
                    self._log(f"Ошибка в цикле генератора (режим: {source_mode}): {e}", "ERROR")
                    import traceback
                    traceback.print_exc()
                    time.sleep(0.1)

                # Ждём до отметки на общей шкале: таймер Windows просыпается с опозданием до 16 мс,
                # и при отсчёте от начала кадра эти опоздания складывались бы в потерю частоты
                now = time.perf_counter()
                next_frame_time = max(next_frame_time + target_interval, now - target_interval)
                sleep_duration = next_frame_time - now
                if sleep_duration > 0:
                    self.pipeline_internal_stop_event.wait(sleep_duration)
            else: 
                self.pipeline_internal_stop_event.wait(0.01)

        # Очистка при выходе из цикла
        if sct_instance_local: # Закрываем локальный экземпляр mss
            try:
                sct_instance_local.close()
                self._log("Локальный экземпляр MSS (sct) закрыт.", "DEBUG")
            except Exception as e:
                self._log(f"Ошибка при закрытии локального экземпляра MSS: {e}", "WARN")
        self._sct_instance_local_to_generator_thread = None # Сбрасываем ссылку

        self._log("Поток генератора остановлен.", "DEBUG")

    def _consumer_loop(self):
        """Цикл потока обработки и отправки кадров клиенту."""
        self._log("Поток потребителя запускается.", "DEBUG")
        self._last_sent_image = None
        self._current_dynamic_threshold = self.config.get('min_dirty_rect_threshold', 10)
        self._frame_processing_times_history.clear()

        self.metrics['current_dynamic_threshold'].labels(pipeline_name=self.name).set(self._current_dynamic_threshold)
        self.metrics['consumer_calculated_fps'].labels(pipeline_name=self.name).set(0)

        target_fps_val = self.config.get('target_fps', 15.0)
        history_size = self.config.get('fps_history_size', 10)
        hyst_factor = self.config.get('fps_hysteresis_factor', 0.1)
        min_thresh = self.config.get('min_dirty_rect_threshold', 5)
        max_thresh = self.config.get('max_dirty_rect_threshold', 30)
        step_up = self.config.get('threshold_adjustment_step_up', 10)
        step_down = self.config.get('threshold_adjustment_step_down', 5)
        max_chunk_data = self.config.get('max_chunk_data_size', 8192)
        exact_refresh_interval = self.config.get('exact_refresh_interval_sec', 2.0)
        # perf_counter: у time.monotonic() в Windows шаг ~16 мс, быстрые кадры давали бы 0 FPS
        last_exact_refresh_time = time.perf_counter()

        while not self.pipeline_internal_stop_event.is_set() and not self.global_server_stop_event.is_set():
            try:
                raw_frame = self.frames_queue.get(timeout=0.1)
                q_size = self.frames_queue.qsize()
                self.metrics['frames_queue_size'].labels(pipeline_name=self.name).observe(q_size)

                loop_processing_start_time = time.perf_counter()

                if not isinstance(raw_frame, Image.Image):
                    self._log(f"Получен неверный тип кадра: {type(raw_frame)}. Пропуск.", "WARN")
                    self.frames_queue.task_done(); continue
                
                resize_start_time = time.monotonic()
                img_resized = raw_frame.resize(
                    (self.config['target_width'], self.config['target_height']),
                    Image.Resampling.LANCZOS
                )
                self.metrics['frame_processing_time'].labels(stage='resize_thread', pipeline_name=self.name).observe(time.monotonic() - resize_start_time)

                # Периодически досылаем и те отличия, которые меньше порога
                diff_threshold = self._current_dynamic_threshold
                if loop_processing_start_time - last_exact_refresh_time >= exact_refresh_interval:
                    diff_threshold = 0
                    last_exact_refresh_time = loop_processing_start_time

                dirty_rects_list = list(self._find_dirty_rects(self._last_sent_image, img_resized, diff_threshold))
                if self._udp_sender:
                    dirty_rects_list += self._udp_sender.take_lost_rects(dirty_rects_list)

                socket_error_this_frame = False
                chunks_sent_this_frame = 0
                bytes_sent_this_frame = 0
                send_duration_this_frame_start = 0

                if dirty_rects_list:
                    frame_rgb565 = self._image_to_rgb565(img_resized)
                    send_duration_this_frame_start = time.monotonic()
                    if self._udp_sender:
                        packet_sizes = self._udp_sender.send_frame(frame_rgb565, dirty_rects_list)
                        chunks_sent_this_frame = len(packet_sizes)
                        bytes_sent_this_frame = sum(packet_sizes)
                        for packet_size in packet_sizes:
                            self.metrics['packet_size_bytes'].labels(pipeline_name=self.name).observe(packet_size)
                    for x, y, w, h in (dirty_rects_list if not self._udp_sender else ()):
                        full_rect_data_size = w * h * 2
                        if full_rect_data_size > max_chunk_data:
                            bytes_per_row = w * 2
                            if bytes_per_row == 0: continue
                            chunk_h = max(1, max_chunk_data // bytes_per_row if bytes_per_row > 0 else h)
                            
                            for current_y_offset in range(0, h, chunk_h):
                                actual_chunk_h = min(chunk_h, h - current_y_offset)
                                if actual_chunk_h <= 0: continue

                                chunk_y = y + current_y_offset
                                chunk_data_bytes = frame_rgb565[chunk_y:chunk_y + actual_chunk_h, x:x + w].tobytes()

                                packet_to_send = self._pack_update_packet(x, chunk_y, w, actual_chunk_h, chunk_data_bytes)
                                
                                try:
                                    if not self.client_connection: raise socket.error("Client connection is None")
                                    self.client_connection.sendall(packet_to_send)
                                    chunks_sent_this_frame +=1
                                    bytes_sent_this_frame += len(packet_to_send)
                                except socket.error as e:
                                    self._log(f"Ошибка сокета при отправке чанка: {e}", "WARN")
                                    self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
                                    socket_error_this_frame = True; break 
                            if socket_error_this_frame: break
                        else: 
                            region_data_bytes = frame_rgb565[y:y + h, x:x + w].tobytes()

                            packet_to_send = self._pack_update_packet(x,y,w,h,region_data_bytes)
                            try:
                                if not self.client_connection: raise socket.error("Client connection is None")
                                self.client_connection.sendall(packet_to_send)
                                chunks_sent_this_frame += 1
                                bytes_sent_this_frame += len(packet_to_send)
                            except socket.error as e:
                                self._log(f"Ошибка сокета при отправке региона: {e}", "WARN")
                                self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
                                socket_error_this_frame = True; break
                    
                    if socket_error_this_frame:
                        raise socket.error("Ошибка сокета при отправке данных кадра") 

                    self._sent_frames.append((time.perf_counter(), bytes_sent_this_frame))
                    self.metrics['chunks_per_frame'].labels(pipeline_name=self.name).observe(chunks_sent_this_frame)
                    if send_duration_this_frame_start > 0 :
                        self.metrics['dirty_rects_send_duration_seconds'].labels(pipeline_name=self.name).observe(time.monotonic() - send_duration_this_frame_start)

                    # Запоминаем только отправленные области: неотправленные отличия
                    # должны накапливаться, пока не превысят порог
                    if self._last_sent_image is None or self._last_sent_image.size != img_resized.size:
                        self._last_sent_image = img_resized.copy()
                    else:
                        for x, y, w, h in dirty_rects_list:
                            self._last_sent_image.paste(img_resized.crop((x, y, x + w, y + h)), (x, y))

                self.metrics['frames_processed_total'].labels(pipeline_name=self.name).inc()

                frame_total_processing_time = time.perf_counter() - loop_processing_start_time
                self._frame_processing_times_history.append(frame_total_processing_time)
                
                if len(self._frame_processing_times_history) >= history_size and history_size > 0:
                    avg_time = sum(self._frame_processing_times_history) / len(self._frame_processing_times_history)
                    current_fps = 1.0 / avg_time if avg_time > 0 else 0.0
                    self.metrics['consumer_calculated_fps'].labels(pipeline_name=self.name).set(current_fps)

                    hysteresis = target_fps_val * hyst_factor
                    old_thresh = self._current_dynamic_threshold

                    if current_fps < target_fps_val - hysteresis:
                        self._current_dynamic_threshold = min(max_thresh, self._current_dynamic_threshold + step_up)
                    elif current_fps > target_fps_val + hysteresis:
                         self._current_dynamic_threshold = max(min_thresh, self._current_dynamic_threshold - step_down)
                    
                    if old_thresh != self._current_dynamic_threshold:
                        self.metrics['current_dynamic_threshold'].labels(pipeline_name=self.name).set(self._current_dynamic_threshold)
                
                self.metrics['frame_processing_time'].labels(stage='full_consumer_loop_thread', pipeline_name=self.name).observe(frame_total_processing_time)
                self.frames_queue.task_done()

            except queue.Empty:
                continue 
            except socket.error as e: 
                self._log(f"Ошибка сокета в цикле потребителя: {e}. Остановка потребителя для текущей сессии.", "WARN")
                if self._udp_sender: self.metrics['connection_errors_total'].labels(pipeline_name=self.name).inc()
                self.metrics['consumer_calculated_fps'].labels(pipeline_name=self.name).set(0)
                break 
            except Exception as e:
                self._log(f"Неожиданная ошибка в цикле потребителя: {e}", "ERROR")
                import traceback
                traceback.print_exc()
                self.metrics['consumer_calculated_fps'].labels(pipeline_name=self.name).set(0)
                break

        self._log("Поток потребителя остановлен.", "DEBUG")

    def _cleanup_active_session(self):
        """Останавливает внутренние потоки и закрывает клиентское соединение."""
        self._log("Очистка активной сессии клиента...", "DEBUG")
        if self._client_address:
            self._log("Клиент отключён.")
        self._client_address = None
        self._sent_frames.clear()
        if not self.pipeline_internal_stop_event.is_set():
            self.pipeline_internal_stop_event.set()

        if self._generator_thread and self._generator_thread.is_alive():
            self._log("Ожидание остановки потока генератора...", "DEBUG")
            self._generator_thread.join(timeout=2)
            if self._generator_thread.is_alive(): self._log("Поток генератора не остановился.", "WARN")
        self._generator_thread = None 

        if self._consumer_thread and self._consumer_thread.is_alive():
            self._log("Ожидание остановки потока потребителя...", "DEBUG")
            self._consumer_thread.join(timeout=3) 
            if self._consumer_thread.is_alive(): self._log("Поток потребителя не остановился.", "WARN")
        self._consumer_thread = None 

        if self._udp_sender:
            self._udp_sender.close()
        self._udp_sender = None

        if self.client_connection:
            try:
                self.client_connection.close()
                self._log("Клиентское соединение закрыто.", "DEBUG")
            except Exception as e:
                self._log(f"Ошибка при закрытии клиентского соединения: {e}", "WARN")
        self.client_connection = None
        
        if self._generator_instance and hasattr(self._generator_instance, 'stop'):
            try:
                self._log(f"Остановка экземпляра генератора ({type(self._generator_instance).__name__})...", "DEBUG")
                self._generator_instance.stop()
            except Exception as e: self._log(f"Ошибка при вызове stop() для экземпляра генератора: {e}", "WARN")
        self._generator_instance = None

        if self._sct_instance_local_to_generator_thread: # Проверяем и закрываем, если был создан
            try:
                self._log("Закрытие локального экземпляра mss (если был)...", "DEBUG")
                self._sct_instance_local_to_generator_thread.close()
            except Exception as e: self._log(f"Ошибка при закрытии локального экземпляра sct: {e}", "WARN")
        self._sct_instance_local_to_generator_thread = None
        
        self._log("Очистка очереди кадров...", "DEBUG")
        while not self.frames_queue.empty():
            try: self.frames_queue.get_nowait(); self.frames_queue.task_done()
            except queue.Empty: break
        self._last_sent_image = None # Сброс для следующей сессии
        self._log("Активная сессия очищена.", "DEBUG")

    def start_pipeline_manager(self):
        """Запускает основной цикл прослушивания и управления пайплайном в отдельном потоке."""
        self.manager_thread = threading.Thread(target=self._listening_loop, daemon=True, name=f"Manager_{self.name}")
        self.manager_thread.start()
        self._log("Управляющий поток (менеджер пайплайна) запущен.", "DEBUG")

    def stop_pipeline_manager(self):
        """Инициирует полную остановку пайплайна (вызывается извне)."""
        self._log("Получен внешний сигнал на полную остановку пайплайна.", "DEBUG")
        if not self.pipeline_internal_stop_event.is_set(): # Сигнал для generator/consumer
            self.pipeline_internal_stop_event.set()
        # global_server_stop_event уже должен быть установлен извне для остановки _listening_loop

        if self.server_socket: # Закрываем слушающий сокет, чтобы прервать accept
            try:
                self.server_socket.close() 
                self._log("Серверный (слушающий) сокет закрыт для прерывания accept.", "DEBUG")
            except Exception as e:
                self._log(f"Ошибка при закрытии серверного сокета во время остановки: {e}", "WARN")
        
    def join_manager_thread(self, timeout=None):
        """Ожидает завершения управляющего потока пайплайна (_listening_loop)."""
        if self.manager_thread and self.manager_thread.is_alive():
            self._log(f"Ожидание завершения управляющего потока (timeout={timeout}s)...", "DEBUG")
            self.manager_thread.join(timeout=timeout)
            if self.manager_thread.is_alive():
                self._log(f"Управляющий поток не завершился за {timeout}s.", "WARN")
            else:
                self._log("Управляющий поток успешно завершен.", "DEBUG")

    def _listening_loop(self):
        """Основной цикл менеджера пайплайна."""
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # В Windows SO_REUSEADDR позволил бы двум серверам занять один порт
        if sys.platform != 'win32':
            self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.settimeout(1.0) 

        try:
            self.server_socket.bind(('', self.port))
            self.server_socket.listen(1)
            self._log(f"Ждём подключения на порту {self.port}.")
        except Exception as e:
            self._log(f"КРИТИЧЕСКАЯ ОШИБКА: Не удалось забиндить или слушать порт {self.port}: {e}", "ERROR")
            if self.server_socket: self.server_socket.close() 
            self._error = f"Порт {self.port} занят или недоступен"
            return 

        while not self.global_server_stop_event.is_set():
            self._apply_pending_config()
            try:
                self.client_connection, client_address = self.server_socket.accept()
                self.client_connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.client_connection.settimeout(self.config.get('socket_timeout', 2.0))
                
                self._log(f"Клиент {client_address[0]} подключён.")
                self.metrics['reconnections_total'].labels(pipeline_name=self.name).inc()

                self.pipeline_internal_stop_event.clear()

                if self.config.get('udp_enabled', True):
                    self._udp_sender = UdpFrameSender.handshake(
                        self.client_connection, self.config.get('udp_max_rate_kbps', 2200) * 1000)
                self._log("Передача кадров по " + ("UDP." if self._udp_sender else "TCP."))
                self._client_address = client_address[0]

                if self._pending_config is not None:
                    self._apply_pending_config()
                if not self._initialize_generator_instance():
                    self._log("Не удалось инициализировать экземпляр генератора. Закрытие соединения.", "ERROR")
                    self._cleanup_active_session()
                    self._error = "Источник изображения не запустился, подробности в журнале"
                    self.global_server_stop_event.wait(2.0) # Плата подключается снова сразу, не засоряем журнал
                    continue
                self._error = None

                self._generator_thread = threading.Thread(target=self._generator_loop, daemon=True, name=f"{self.name}_Gen")
                self._consumer_thread = threading.Thread(target=self._consumer_loop, daemon=True, name=f"{self.name}_Con")

                self._generator_thread.start()
                self._consumer_thread.start()

                while self._consumer_thread.is_alive() and not self.global_server_stop_event.is_set():
                    self._consumer_thread.join(timeout=0.2) 

                if self.global_server_stop_event.is_set():
                    self._log("Получен глобальный сигнал остановки сервера во время активной сессии клиента.", "DEBUG")
                elif not self._consumer_thread.is_alive(): 
                    self._log("Поток потребителя завершил работу.", "DEBUG")
                
                self._cleanup_active_session()

            except socket.timeout: 
                continue 
            except OSError as e:
                if self.global_server_stop_event.is_set(): # Ошибка из-за закрытия сокета при остановке
                    self._log(f"Ошибка сокета '{e}' при accept, вероятно, из-за остановки сервера.", "DEBUG")
                    break 
                else: # Другая ошибка сокета
                    self._log(f"Ошибка сокета '{e}' при accept. Пауза перед повторной попыткой...", "ERROR")
                    time.sleep(1) 
            except Exception as e:
                self._log(f"Неожиданная ошибка в цикле прослушивания/подключения: {e}", "ERROR")
                import traceback
                traceback.print_exc()
                if self.client_connection or self._consumer_thread or self._generator_thread:
                     self._cleanup_active_session()
                time.sleep(1)

        self._log("Получен сигнал глобальной остановки или критическая ошибка. Завершение цикла прослушивания.", "DEBUG")
        self._cleanup_active_session() 
        
        if self.server_socket:
            try:
                self.server_socket.close()
                self._log("Серверный (слушающий) сокет успешно закрыт.", "DEBUG")
            except Exception as e_sock:
                self._log(f"Ошибка при закрытии серверного (слушающего) сокета: {e_sock}", "WARN")
        
        self._log("Управляющий поток (менеджер пайплайна) полностью остановлен.")