# ui/display_page.py
"""Главный экран: что сейчас на дисплее, состояние связи и выбор источника."""
import asyncio
import socket

import flet as ft
import mss
import psutil

from phone_pipeline import is_phone
from ui.components import (BORDER, ERROR, MUTED, NEUTRAL, SUCCESS, WARNING, MetricTile, StatusChip, card,
                           image_bytes, input_border, number_field, read_number, show_message)
from ui.window_picker import WindowPicker
from window_capture import IS_WINDOWS, is_elsewhere, pauses_when_hidden

SOURCES = {
    'WINDOW_CAPTURE': ('Окно программы', ft.Icons.WINDOW),
    'BROWSER_TAB': ('Вкладка Chrome', ft.Icons.TAB),
    'SCREEN_CAPTURE': ('Область экрана', ft.Icons.CROP),
    'CPU_MONITOR': ('Монитор процессора', ft.Icons.MEMORY),
    'PROMETHEUS_MONITOR': ('Метрики Prometheus', ft.Icons.SHOW_CHART),
    'BIOS': ('Экран BIOS', ft.Icons.TERMINAL),
}
SOURCE_NOTES = {
    'CPU_MONITOR': 'Загрузка ядер и график за последнее время.',
    'PROMETHEUS_MONITOR': 'Адрес сервера и набор метрик задаются в config.yaml: prometheus_url и prometheus_metric_config.',
    'BIOS': 'Неподвижная заставка, удобна для проверки связи и цветов.',
}
ALIGNMENTS = {'left': 'Левая часть', 'center': 'Середина', 'right': 'Правая часть',
              'fit': 'Целиком, с полями'}


def local_addresses():
    """Адреса этого ПК в локальной сети."""
    stats = psutil.net_if_stats()
    return [address.address for name, addresses in psutil.net_if_addrs().items()
            if name in stats and stats[name].isup
            for address in addresses
            if address.family == socket.AF_INET and address.address.startswith(('192.168.', '10.', '172.'))]


class DisplayPage(ft.Column):
    def __init__(self, manager):
        self.index = 0  # какой дисплей открыт
        self._manager = manager
        self._last_frame = None
        self._busy = False

        self._title = ft.Text(size=24, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        self._subtitle = ft.Text(size=13, color=MUTED)
        self._chip = StatusChip()
        self._power = ft.FilledTonalButton('Остановить', icon=ft.Icons.STOP, on_click=self._toggle)

        self._image = ft.Image(src=b'', fit=ft.BoxFit.CONTAIN, gapless_playback=True, visible=False, expand=True)
        self._placeholder_icon = ft.Icon(ft.Icons.WIFI, size=36, color=MUTED)
        self._placeholder_title = ft.Text(size=15, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER)
        self._placeholder_note = ft.Text(size=12, color=MUTED, text_align=ft.TextAlign.CENTER, selectable=True)
        self._placeholder = ft.Column(
            [self._placeholder_icon, self._placeholder_title, self._placeholder_note],
            spacing=8, alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        self._screen = ft.Container(
            ft.Stack([ft.Container(self._placeholder, alignment=ft.Alignment.CENTER, padding=20, expand=True),
                      self._image], fit=ft.StackFit.EXPAND),
            bgcolor='#050608', border_radius=16, border=ft.Border.all(1, BORDER),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS)

        self._fps = MetricTile(ft.Icons.SPEED, 'Кадров в секунду')
        self._traffic = MetricTile(ft.Icons.SWAP_VERT, 'Передача')
        self._protocol = MetricTile(ft.Icons.WIFI, 'Протокол')
        self._board = MetricTile(ft.Icons.DEVELOPER_BOARD, 'Адрес')
        tiles = [ft.Container(tile, col=6)
                 for tile in (self._fps, self._traffic, self._protocol, self._board)]

        # --- Источник ---
        self._source = ft.Dropdown(
            label='Что показывать', border=input_border(), expand=True,
            options=[ft.DropdownOption(key=key, text=text, leading_icon=icon) for key, (text, icon) in SOURCES.items()],
            on_select=self._source_selected)
        self._window_title = ft.Text(max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, weight=ft.FontWeight.W_500)
        self._window_process = ft.Text(size=12, color=MUTED)
        self._alignment = ft.Dropdown(
            label='Если картинка шире экрана', border=input_border(),
            options=[ft.DropdownOption(key=key, text=text) for key, text in ALIGNMENTS.items()],
            on_select=lambda e: self._save({'crop_alignment': self._alignment.value}))
        self._fallback = ft.Switch(
            label='Нет окна: показывать рабочий стол',
            on_change=lambda e: self._save({'window_fallback_to_desktop': self._fallback.value}))
        self._window_hidden = False
        self._hide_button = ft.OutlinedButton('Убрать с экрана', icon=ft.Icons.VISIBILITY_OFF_OUTLINED,
                                              on_click=self._toggle_window, visible=False)
        self._window_note = ft.Text(size=13, color=MUTED, visible=False)
        self._window_options = ft.Column([
            ft.Container(ft.Row([
                ft.Icon(ft.Icons.WINDOW, color=MUTED),
                ft.Column([self._window_title, self._window_process], spacing=2, tight=True, expand=True),
                self._hide_button,
                ft.FilledButton('Выбрать окно', on_click=self._open_picker),
            ], spacing=14), padding=14, border_radius=12, border=ft.Border.all(1, BORDER)),
            self._window_note,
        ], spacing=16, tight=True)
        self._fit_options = ft.Row([self._alignment, self._fallback], spacing=20, run_spacing=12, wrap=True)

        self._tab_icon = ft.Icon(ft.Icons.TAB, color=MUTED)
        self._tab_title = ft.Text(weight=ft.FontWeight.W_500)
        self._tab_note = ft.Text(size=12, color=MUTED)
        self._tab_button = ft.FilledButton('Выбрать вкладку', on_click=self._choose_tab)
        self._tab_options = ft.Container(ft.Row([
            self._tab_icon,
            ft.Column([self._tab_title, self._tab_note], spacing=2, tight=True, expand=True),
            self._tab_button,
        ], spacing=14), padding=14, border_radius=12, border=ft.Border.all(1, BORDER))

        self._region_fields = {
            'left': number_field('Слева', 0, -20000, 20000, 'px'),
            'top': number_field('Сверху', 0, -20000, 20000, 'px'),
            'width': number_field('Ширина', 320, 1, 20000, 'px'),
            'height': number_field('Высота', 240, 1, 20000, 'px'),
        }
        self._region_options = ft.Column([
            ft.ResponsiveRow([ft.Container(field, col={'xs': 6, 'md': 3}) for field in self._region_fields.values()]),
            ft.Row([ft.FilledButton('Применить область', on_click=self._apply_region),
                    ft.TextButton('Весь рабочий стол', on_click=self._fill_desktop)], spacing=12),
        ], spacing=16, tight=True)
        self._source_note = ft.Text(size=13, color=MUTED)

        super().__init__(
            [
                ft.Row([ft.Column([self._title, self._subtitle], spacing=2, tight=True, expand=True),
                        self._chip, self._power], spacing=14),
                ft.ResponsiveRow([
                    ft.Container(self._screen, col={'xs': 12, 'md': 7}),
                    ft.Container(ft.ResponsiveRow(tiles, spacing=12, run_spacing=12), col={'xs': 12, 'md': 5}),
                ], spacing=16, run_spacing=16),
                card(ft.Column([ft.Row([self._source]), self._window_options, self._tab_options,
                                self._fit_options, self._region_options,
                                self._source_note], spacing=16, tight=True),
                     'Источник изображения', 'Изменения применяются сразу'),
            ],
            spacing=20, scroll=ft.ScrollMode.AUTO, expand=True)
        self.load()

    # --- Данные из конфигурации ---

    @property
    def _config(self):
        return self._manager.configs[self.index]

    def load(self):
        """Заполняет экран настройками из конфигурации."""
        config = self._config
        width, height = self._manager.display_size(self.index)
        self._title.value = config['name']
        self._show_size()

        self._source.value = config['image_source_mode']
        self._window_title.value = config.get('window_title') or 'Окно не выбрано'
        self._window_process.value = config.get('window_process') or 'Поиск по названию'
        self._alignment.value = config.get('crop_alignment', 'left')
        self._fallback.value = config.get('window_fallback_to_desktop', True)
        region = config.get('capture_region') or {'left': 0, 'top': 0, 'width': width, 'height': height}
        for name, field in self._region_fields.items():
            field.value = str(region.get(name, 0))
            field.error = None
        self._show_source_options()

    def _show_size(self):
        width, height = self._manager.display_size(self.index)
        kind = 'телефон' if is_phone(self._config) else f"порт {self._config['esp32_port']}"
        self._subtitle.value = f'{width} × {height} · {kind}'
        self._screen.aspect_ratio = max(1.0, width / height)  # вертикальный экран показываем с полями по бокам

    def _show_source_options(self):
        mode = self._source.value
        self._window_options.visible = mode == 'WINDOW_CAPTURE'
        self._tab_options.visible = mode == 'BROWSER_TAB'
        self._fit_options.visible = mode in ('WINDOW_CAPTURE', 'BROWSER_TAB')
        self._fallback.visible = mode == 'WINDOW_CAPTURE'
        self._show_tab_state()
        self._region_options.visible = mode == 'SCREEN_CAPTURE'
        self._source_note.value = SOURCE_NOTES.get(mode, '')
        self._source_note.visible = mode in SOURCE_NOTES

    def _show_tab_state(self):
        shared = self._manager.is_tab_shared(self.index)
        self._tab_icon.color = SUCCESS if shared else MUTED
        self._tab_title.value = 'Вкладка передаётся' if shared else 'Вкладка не выбрана'
        self._tab_note.value = ('Не закрывайте в Chrome страницу Display Hub' if shared
                                else 'В Chrome откроется страница Display Hub, выберите вкладку на ней')
        self._tab_button.content = 'Сменить вкладку' if shared else 'Выбрать вкладку'

    # --- Действия ---

    async def _save(self, values, window_handle=None):
        try:
            await asyncio.to_thread(self._manager.update_display, values, self.index, window_handle)
        except (OSError, ValueError) as error:
            show_message(self.page, f'Не удалось сохранить: {error}', error=True)
        self.load()
        self.update()

    async def _toggle(self, _):
        self._busy = True
        self._power.disabled = True
        self._power.update()
        action = self._manager.stop if self._manager.is_running(self.index) else self._manager.start
        await asyncio.to_thread(action, self.index)
        self._busy = False
        await self.refresh()

    async def _source_selected(self, _):
        mode = self._source.value
        self._show_source_options()
        self.update()
        if mode == self._config['image_source_mode']:
            return
        if mode == 'SCREEN_CAPTURE' and not self._config.get('capture_region'):
            return  # сначала нужна область, режим сохранит «Применить область»
        await self._save({'image_source_mode': mode})

    async def _open_picker(self, _):
        async def picked(window):
            values = {'image_source_mode': 'WINDOW_CAPTURE', 'window_title': window.title}
            if window.process or self._config.get('window_process'):
                values['window_process'] = window.process or None
            await self._save(values, window.handle)

        picker = WindowPicker(picked)
        self.page.show_dialog(picker)
        await picker.refresh()

    async def _show_window_state(self):
        """Кнопка «Убрать с экрана»: есть ли окно и на каком оно столе."""
        index = self.index

        def read():
            handle = self._manager.window_handle(index)
            hidden = handle is not None and is_elsewhere(handle)
            return handle is not None, hidden, hidden and pauses_when_hidden(handle)

        try:
            found, hidden, paused = await asyncio.to_thread(read)
        except Exception:  # окно закрылось во время проверки
            found = hidden = paused = False
        if index != self.index:
            return
        self._window_hidden = hidden
        self._hide_button.visible = IS_WINDOWS and found
        self._hide_button.content = 'Вернуть на экран' if hidden else 'Убрать с экрана'
        self._hide_button.icon = ft.Icons.VISIBILITY_OUTLINED if hidden else ft.Icons.VISIBILITY_OFF_OUTLINED
        self._window_note.visible = hidden
        self._window_note.color = WARNING if paused else MUTED
        self._window_note.value = (
            'Картинка замерла: эта программа не рисует окно на другом рабочем столе. Верните его на экран' if paused
            else 'Окно на отдельном рабочем столе и продолжает передаваться')

    async def _toggle_window(self, _):
        self._hide_button.disabled = True
        self._hide_button.update()
        try:
            await asyncio.to_thread(self._manager.set_window_hidden, not self._window_hidden, self.index)
        except Exception as error:  # окно могло закрыться
            show_message(self.page, f'Не получилось: {error}', error=True)
        self._hide_button.disabled = False
        await self.refresh()

    async def _choose_tab(self, _):
        try:
            await asyncio.to_thread(self._manager.open_share_page, self.index)
        except OSError as error:
            show_message(self.page, f'Не удалось открыть страницу: {error}', error=True)

    async def _apply_region(self, _):
        region = {name: read_number(field) for name, field in self._region_fields.items()}
        self.update()
        if None not in region.values():
            await self._save({'image_source_mode': 'SCREEN_CAPTURE', 'capture_region': region})

    async def _fill_desktop(self, _):
        with mss.mss() as sct:
            desktop = sct.monitors[0]
        for name, field in self._region_fields.items():
            field.value = str(desktop[name])
        await self._apply_region(None)

    # --- Обновление состояния ---

    async def refresh(self):
        """Вызывается несколько раз в секунду, пока экран открыт."""
        index = self.index
        if self._source.value == 'WINDOW_CAPTURE':
            await self._show_window_state()
            if index != self.index:
                return
        status = self._manager.status(index)
        phone = is_phone(self._config)
        self._show_tab_state()
        self._show_size()

        if status is None:
            self._chip.set('Остановлен', NEUTRAL)
            self._set_placeholder(ft.Icons.STOP_CIRCLE_OUTLINED, 'Трансляция остановлена',
                                  (phone and self._manager.phones_error) or
                                  f"Нажмите «Запустить», и {'телефон' if phone else 'плата'} подключится сам{'' if phone else 'а'}")
        elif status.state == 'error':
            self._chip.set('Ошибка', ERROR)
            self._set_placeholder(ft.Icons.ERROR_OUTLINE, status.error, 'Исправьте настройки или запустите заново')
        elif status.state == 'waiting' and phone:
            self._chip.set('Ждём телефон', WARNING)
            self._set_placeholder(ft.Icons.PHONE_ANDROID, 'Ждём телефон',
                                  'Откройте на нём Display Hub. Телефон и этот ПК должны быть в одной сети')
        elif status.state == 'waiting':
            self._chip.set('Ждём плату', WARNING)
            addresses = ', '.join(local_addresses()) or 'не определён'
            self._set_placeholder(ft.Icons.WIFI_FIND, f"Ждём подключения на порту {self._config['esp32_port']}",
                                  f'Адрес этого ПК: {addresses}\nОн должен совпадать с server_ip в прошивке')
        else:
            self._chip.set('Подключён', SUCCESS)

        if not self._busy:
            running = status is not None and self._manager.is_running(index)
            self._power.disabled = False
            self._power.content = 'Остановить' if running else 'Запустить'
            self._power.icon = ft.Icons.STOP if running else ft.Icons.PLAY_ARROW

        connected = status is not None and status.state == 'connected'
        if connected:
            self._fps.set(f'{status.fps:.1f}', 'картинка меняется' if status.fps else 'картинка неподвижна')
            self._traffic.set(f'{status.bytes_per_second / 1000:.0f} КБ/с', 'сжатые кадры' if phone else 'только изменения')
            self._protocol.set(status.protocol, 'кадры по TCP' if phone else
                               'быстрая передача' if status.protocol == 'UDP' else 'медленнее UDP')
            self._board.set(status.client_address, 'на связи')
        else:
            for tile in (self._fps, self._traffic, self._protocol, self._board):
                tile.set('—')

        frame = self._manager.preview(index) if connected else None
        if frame is None:
            self._image.visible = False
            self._last_frame = None
            if connected:
                self._set_placeholder(ft.Icons.HOURGLASS_EMPTY, 'Готовим первый кадр', '')
        else:
            pixels = frame.tobytes()
            if pixels != self._last_frame:
                self._last_frame = pixels
                frame.thumbnail((960, 960))
                data = await asyncio.to_thread(image_bytes, frame)
                if index != self.index:
                    return  # пока сжимали кадр, открыли другой дисплей
                self._image.src = data
            self._image.visible = True
        self._placeholder.visible = not self._image.visible
        self.update()

    def _set_placeholder(self, icon, title, note):
        self._placeholder_icon.icon = icon
        self._placeholder_title.value = title
        self._placeholder_note.value = note
