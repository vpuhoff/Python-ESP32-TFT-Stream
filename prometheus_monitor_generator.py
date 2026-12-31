# prometheus_monitor_generator.py

import time
import threading
import math
from collections import deque
from datetime import datetime, timedelta
from PIL import Image # Для создания начального холста
# Импорт нового графического движка
from graphics_engine import MonitorGraphicsEngine # Убедитесь, что graphics_engine.py доступен
# Клиент Prometheus все еще нужен здесь
from prometheus_api_client import PrometheusConnect, PrometheusApiClientException
from copy import deepcopy # Для глубокого копирования словарей и списков

# --- Конфигурация по умолчанию для этого модуля (может быть переопределена извне) ---
DEFAULT_PROMETHEUS_URL = "http://127.0.0.1:9090/"
DEFAULT_RESOLUTION = (640, 480) # Это разрешение холста, на котором будет рисовать graphics_engine
DEFAULT_HISTORY_LENGTH = 120    # Количество точек истории для хранения и отображения
DEFAULT_UPDATE_INTERVAL = 1.0   # Интервал обновления данных Prometheus в секундах
DEFAULT_FONT_PATH = "bahnschrift.ttf" # Путь к файлу шрифта по умолчанию

# Размеры шрифтов по умолчанию (будут переданы в graphics_engine)
DEFAULT_TITLE_FONT_SIZE = 18
DEFAULT_VALUE_FONT_SIZE = 36
DEFAULT_UNIT_FONT_SIZE = 20

# Цвета по умолчанию (будут переданы в graphics_engine). Необязательные: card, warning, critical
DEFAULT_COLORS = {
    "background": (8, 10, 16),
    "foreground": (150, 162, 184),   # названия и единицы измерения
    "value_color": (240, 244, 252),
    "graph_line": (56, 189, 248),    # для метрик без своего цвета
    "error": (255, 95, 86),
}

# Конфигурация метрик по умолчанию
# Эта структура определяет, какие метрики запрашивать и как их отображать.
# 'query_used' и 'query_total' для RAM, 'query_write' и 'query_read' для диска.
DEFAULT_METRIC_CONFIG = {
    "gpu_load": {
        "title": "GPU LOAD",
        "query": 'avg(nvidia_smi_utilization_gpu_ratio * 100) or on() vector(0)', # or on() vector(0) для значения по умолчанию
        "unit": "%",
        "color": (74, 222, 128),
        "range": (0, 100), # Диапазон для оси Y графика
    },
    "gpu_ram": {
        "title": "GPU RAM",
        "query": 'avg(nvidia_smi_memory_used_bytes / nvidia_smi_memory_total_bytes * 100) or on() vector(0)',
        "unit": "%",
        "color": (56, 189, 248),
        "range": (0, 100),
    },
    "gpu_temp": {
        "title": "GPU TEMP",
        "query": 'avg(nvidia_smi_temperature_gpu) or on() vector(0)',
        "unit": "°C",
        "color": (251, 146, 60),
        "range": (20, 100),
    },
    "cpu_load": {
        "title": "CPU LOAD",
        # Запрос для Windows. Для Linux/macOS используйте node_exporter метрики, например:
        # 'avg(100 - (avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100)) or on() vector(0)'
        "query": '(1 - avg(rate(windows_cpu_time_total{mode="idle"}[1m]))) * 100 or on() vector(0)',
        "unit": "%",
        "color": (250, 204, 21),
        "range": (0, 100),
    },
    "ram_usage": {
        "title": "RAM USAGE",
        # Запросы для Windows. Для Linux/macOS:
        # 'query_used': 'node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes or on() vector(0)',
        # 'query_total': 'node_memory_MemTotal_bytes or on() vector(0)',
        "query_used": 'windows_os_visible_memory_bytes - windows_os_physical_memory_free_bytes or on() vector(0)',
        "query_total": 'windows_os_visible_memory_bytes or on() vector(0)', # Используется для динамического диапазона графика
        "unit": "GB", # Единица отображения значения
        "color": (192, 132, 252),
        "range": None, # Динамический диапазон (0 до total RAM)
    },
    "disk_usage": {
        "title": "DISK R/W",
        # Запросы для Windows. Для Linux/macOS:
        # 'query_write': 'sum(rate(node_disk_written_bytes_total[1m])) or on() vector(0)',
        # 'query_read': 'sum(rate(node_disk_read_bytes_total[1m])) or on() vector(0)',
        "query_write": 'sum(rate(windows_logical_disk_write_bytes_total[1m])) or on() vector(0)',
        "query_read": 'sum(rate(windows_logical_disk_read_bytes_total[1m])) or on() vector(0)',
        "unit": "B/s", # Базовая единица для форматирования отображения
        "color_write": (244, 114, 182),
        "color_read": (45, 212, 191),
        "range": None, # Динамический диапазон на основе недавнего максимума
    },
}

# Расположение ячеек на сетке по умолчанию
DEFAULT_GRID_LAYOUT = [
    ["gpu_load", "gpu_ram", "gpu_temp"],
    ["cpu_load", "ram_usage", "disk_usage"],
]


class PrometheusMonitorGenerator:
    """
    Извлекает системные метрики из Prometheus и использует графический движок
    для генерации кадров визуализации.
    """
    def __init__(self,
                 resolution=DEFAULT_RESOLUTION,
                 font_path=DEFAULT_FONT_PATH,
                 colors=None, # Ожидается словарь, если None, используются DEFAULT_COLORS
                 metric_config=None, # Ожидается словарь, если None, DEFAULT_METRIC_CONFIG
                 grid_layout=None, # Ожидается список списков, если None, DEFAULT_GRID_LAYOUT
                 title_font_size=DEFAULT_TITLE_FONT_SIZE,
                 value_font_size=DEFAULT_VALUE_FONT_SIZE,
                 unit_font_size=DEFAULT_UNIT_FONT_SIZE,
                 prometheus_url=DEFAULT_PROMETHEUS_URL,
                 history_length=DEFAULT_HISTORY_LENGTH,
                 update_interval=DEFAULT_UPDATE_INTERVAL
                 ):
        print("Инициализация PrometheusMonitorGenerator...")
        self.prometheus_url = prometheus_url
        self.resolution = resolution # Разрешение холста для отрисовки
        self.history_length = history_length
        self.update_interval = update_interval

        # Используем переданные конфигурации или значения по умолчанию
        self._font_path = font_path
        self._colors = {**DEFAULT_COLORS, **(colors or {})}
        self._metric_config = metric_config if metric_config is not None else deepcopy(DEFAULT_METRIC_CONFIG)
        self._grid_layout = grid_layout if grid_layout is not None else deepcopy(DEFAULT_GRID_LAYOUT)
        
        # Размеры шрифтов
        self._title_font_size = title_font_size
        self._value_font_size = value_font_size
        self._unit_font_size = unit_font_size

        self.prom = None
        try:
            # Таймаут соединения можно настроить через custom_config={'timeout': 5}
            self.prom = PrometheusConnect(url=self.prometheus_url, disable_ssl=True)
            if not self.prom.check_prometheus_connection():
                print(f"ПРЕДУПРЕЖДЕНИЕ: Начальная проверка соединения с Prometheus не удалась по адресу {self.prometheus_url}. Попытки будут продолжены.")
            else:
                 print(f"Успешное подключение к Prometheus по адресу {self.prometheus_url}")
        except Exception as e:
            print(f"ПРЕДУПРЕЖДЕНИЕ: Не удалось подключиться или проверить Prometheus по адресу {self.prometheus_url}: {e}. Попытки будут продолжены.")

        # Для каждого значения: имя -> запрос. Диск и память состоят из двух значений
        self._queries = {}
        for key, config_item in self._metric_config.items():
            if key == "disk_usage":
                self._queries['disk_read'] = config_item['query_read']
                self._queries['disk_write'] = config_item['query_write']
            elif key == "ram_usage":
                self._queries['ram_used'] = config_item['query_used']
                self._queries['ram_total'] = config_item['query_total']
            else:
                self._queries[key] = config_item['query']
        # None в истории означает, что данных в этот момент не было
        self.metric_data = {name: {"history": deque(maxlen=self.history_length), "current": None}
                            for name in self._queries}
        self._history_loaded = False
        self._data_changed = True
        self._last_frame = None

        # --- Инициализация графического движка ---
        try:
             self.graphics = MonitorGraphicsEngine(
                 resolution=self.resolution,
                 font_path=self._font_path,
                 colors=self._colors,
                 grid_layout=self._grid_layout,
                 metric_config=self._metric_config,
                 title_font_size=self._title_font_size,
                 value_font_size=self._value_font_size,
                 unit_font_size=self._unit_font_size,
                 history_length=self.history_length
             )
        except (ValueError, RuntimeError, IOError) as e:
             print(f"КРИТИЧЕСКАЯ ОШИБКА: Не удалось инициализировать MonitorGraphicsEngine: {e}")
             raise # Перевыбрасываем критическую ошибку

        # Настройка и запуск потока сбора данных
        self._lock = threading.Lock() # Блокировка для доступа к self.metric_data
        self._stop_event = threading.Event() # Событие для сигнала остановки потока
        self._data_thread = threading.Thread(target=self._data_collection_loop, daemon=True)
        self._data_thread.start()
        print("Фоновый поток сбора данных Prometheus запущен.")
        print("PrometheusMonitorGenerator успешно инициализирован.")

    def _fetch_metric(self, query):
        """Извлекает одно значение метрики из Prometheus."""
        if not self.prom:
            # print("ПРЕДУПРЕЖДЕНИЕ: Соединение с Prometheus недоступно для извлечения метрики.")
            return None 

        try:
            result = self.prom.custom_query(query=query)
            if result and isinstance(result, list) and len(result) > 0 and \
               isinstance(result[0], dict) and 'value' in result[0] and \
               isinstance(result[0]['value'], (list, tuple)) and len(result[0]['value']) == 2:
                raw_value = result[0]['value'][1] # Второе значение - это само значение метрики
                try:
                    if isinstance(raw_value, str) and raw_value.lower() == 'nan':
                         return math.nan 
                    return float(raw_value)
                except (ValueError, TypeError):
                     print(f"ПРЕДУПРЕЖДЕНИЕ: Не удалось конвертировать значение '{raw_value}' в float для запроса '{query}'.")
                     return None
            else:
                # Запрос вернул данные, но не в ожидаемом формате, или пустой результат
                # print(f"ПРЕДУПРЕЖДЕНИЕ: Нет данных или неожиданный формат для запроса '{query}'. Результат: {result}")
                return None
        except PrometheusApiClientException as e: # Специфичная ошибка клиента API
            print(f"ОШИБКА API Prometheus при запросе '{query}': {e}")
            # Можно попытаться переустановить соединение self.prom = None ?
            return None
        except ConnectionError as e: # requests.exceptions.ConnectionError
            print(f"ОШИБКА СОЕДИНЕНИЯ Prometheus при запросе '{query}': {e}")
            self.prom = None # Сбрасываем соединение, чтобы попытаться переподключиться в _data_collection_loop
            return None
        except Exception as e:
            print(f"ПРЕДУПРЕЖДЕНИЕ: Неожиданная ошибка при извлечении запроса '{query}': {type(e).__name__} - {e}")
            return None

    def _load_history(self):
        """Заполняет графики прошлыми значениями, чтобы они не начинались с пустого места."""
        self._history_loaded = True
        end = datetime.now()
        start = end - timedelta(seconds=self.update_interval * (self.history_length - 1))
        for name, query in self._queries.items():
            if self._stop_event.is_set():
                return
            try:
                result = self.prom.custom_query_range(query=query, start_time=start, end_time=end,
                                                      step=str(self.update_interval))
            except Exception as e:
                print(f"ПРЕДУПРЕЖДЕНИЕ: Не удалось получить историю для запроса '{query}': {e}")
                return
            if result:
                values = [float(value) for _, value in result[0].get('values', ())]
                with self._lock:
                    history = self.metric_data[name]["history"]
                    history.extend(value if math.isfinite(value) else None for value in values)

    def _data_collection_loop(self):
        """Фоновый цикл для периодического извлечения метрик из Prometheus."""
        print("Цикл сбора данных Prometheus запускается.")
        while not self._stop_event.is_set():
            loop_start_time = time.time()
            
            # Попытка (пере)подключения, если self.prom отсутствует
            if not self.prom:
                try:
                    print("Попытка установить/восстановить соединение с Prometheus...")
                    self.prom = PrometheusConnect(url=self.prometheus_url, disable_ssl=True)
                    if not self.prom.check_prometheus_connection():
                        print(f"ПРЕДУПРЕЖДЕНИЕ: Попытка (пере)подключения к Prometheus не удалась.")
                        self.prom = None # Оставляем None, если не удалось
                    else:
                        print("Соединение с Prometheus успешно установлено/восстановлено.")
                except Exception as e:
                    print(f"ПРЕДУПРЕЖДЕНИЕ: Ошибка при попытке (пере)подключения к Prometheus: {e}")
                    self.prom = None

            if self.prom and not self._history_loaded:
                self._load_history()

            values = {name: self._fetch_metric(query) if self.prom else None
                      for name, query in self._queries.items()}
            with self._lock:
                for name, value in values.items():
                    if value is not None and not math.isfinite(value):
                        value = None
                    self.metric_data[name]["current"] = value
                    self.metric_data[name]["history"].append(value)
                self._data_changed = True

            # Ожидание до следующего интервала обновления
            fetch_duration = time.time() - loop_start_time
            sleep_time = max(0, self.update_interval - fetch_duration)
            self._stop_event.wait(sleep_time) # Ждем с возможностью прерывания

        print("Цикл сбора данных Prometheus остановлен.")

    def generate_image_frame(self, target_image: Image.Image):
        """
        Генерирует кадр монитора на предоставленном target_image, используя графический движок.
        target_image - это PIL.Image объект, на котором будет производиться отрисовка.
        """
        with self._lock:
            changed, self._data_changed = self._data_changed, False
            if changed:
                data = {name: {"history": list(item["history"]), "current": item["current"]}
                        for name, item in self.metric_data.items()}
        # Данные приходят раз в секунду, а кадры запрашиваются чаще: повторы не перерисовываем
        if changed or self._last_frame is None or self._last_frame.size != target_image.size:
            if changed:
                self._last_data = data
            self._last_frame = Image.new('RGB', target_image.size)
            self.graphics.draw_frame(self._last_frame, self._last_data)
        target_image.paste(self._last_frame, (0, 0))
        return target_image

    def stop(self):
        """Останавливает фоновый поток сбора данных."""
        print("Остановка потока сбора данных PrometheusMonitorGenerator...")
        self._stop_event.set()
        if hasattr(self, '_data_thread') and self._data_thread.is_alive():
            # Таймаут, чтобы не блокировать основной поток надолго
            self._data_thread.join(timeout=max(1.0, self.update_interval * 2 + 1)) 
        if hasattr(self, '_data_thread') and self._data_thread.is_alive():
            print("ПРЕДУПРЕЖДЕНИЕ: Поток сбора данных Prometheus не остановился корректно.")
        else:
            print("Поток сбора данных Prometheus остановлен.")

    # --- Для использования с 'with' (если нужно) ---
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()

# --- Пример использования (если запускать этот файл напрямую) ---
if __name__ == "__main__":
    print("Запуск примера Prometheus Monitor Generator...")
    # Для копирования вложенных словарей при использовании значений по умолчанию
    from copy import deepcopy 

    monitor_instance = None 
    try:
        # Создаем экземпляр генератора (он также создает графический движок)
        # Конфигурация берется из констант, определенных выше в этом файле,
        # или может быть передана в конструктор.
        monitor_instance = PrometheusMonitorGenerator(
            # Здесь можно переопределить параметры, например:
            # resolution=(320,240),
            # prometheus_url="http://другой-прометеус:9090",
            # title_font_size=16 
        )

        # Создаем начальный пустой холст изображения
        # Разрешение должно соответствовать разрешению, с которым был инициализирован генератор
        img_canvas = Image.new('RGB', monitor_instance.resolution, color=monitor_instance._colors.get("background", (0,0,0)))

        frame_count = 0
        max_frames_to_generate = 10 # Сгенерируем 10 кадров для примера
        print(f"Генерация до {max_frames_to_generate} кадров (нажмите Ctrl+C для остановки)...")

        while frame_count < max_frames_to_generate:
            start_render_time = time.time()

            # Используем метод для генерации содержимого кадра
            monitor_instance.generate_image_frame(img_canvas)

            # Сохраняем или отображаем кадр
            try:
                img_canvas.save(f"prometheus_monitor_frame_{frame_count:03d}.png")
                print(f"\rСгенерирован кадр: {frame_count+1}/{max_frames_to_generate}", end="")
            except Exception as e:
                print(f"\nОшибка сохранения кадра изображения: {e}")
                # Решить, должен ли цикл прерываться при ошибке сохранения

            frame_count += 1

            # Ожидаем перед следующим кадром
            elapsed_time = time.time() - start_render_time
            # Используем интервал обновления монитора как целевую частоту кадров
            sleep_duration = max(0, monitor_instance.update_interval - elapsed_time)
            time.sleep(sleep_duration)
            
            if monitor_instance._stop_event.is_set(): # Если поток сбора данных остановился
                print("\nПоток сбора данных был остановлен, прекращаем генерацию.")
                break


        print("\nЗавершение генерации кадров.")

    except ConnectionError as e: # Если Prometheus недоступен при инициализации
         print(f"\nОшибка соединения: {e}")
    except RuntimeError as e: # Например, ошибка инициализации graphics_engine
         print(f"\nОшибка выполнения: {e}")
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")
    except Exception as e:
        print(f"\nПроизошла непредвиденная ошибка: {type(e).__name__} - {e}")
        import traceback
        traceback.print_exc()
    finally:
        if monitor_instance:
            print("Обеспечение остановки монитора...")
            monitor_instance.stop()
        print("Пример Prometheus Monitor Generator завершен.")