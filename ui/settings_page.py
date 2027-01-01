# ui/settings_page.py
"""Настройки дисплея, качества изображения и экспорта метрик."""
import asyncio

import flet as ft

from phone_pipeline import DEFAULT_MAX_SIDE, DEFAULT_QUALITY, is_phone
from ui.components import (ERROR, MUTED, NEUTRAL, SUCCESS, StatusChip, card, heading, input_border,
                           number_field, read_number, show_message)


MAX_SIDES = {960: 'Экономно, до 960 px', 1280: 'Обычно, до 1280 px', 1920: 'Чётко, до 1920 px'}


class SettingsPage(ft.Column):
    def __init__(self, manager, on_saved, on_removed):
        self.index = 0  # какой дисплей открыт
        self._manager = manager
        self._on_saved = on_saved
        self._on_removed = on_removed

        self._name = ft.TextField(label='Название', border=input_border())
        self._port = number_field('Порт для платы', 8888, 1, 65535, helper='Как server_port в прошивке')
        self._width = number_field('Ширина экрана', 320, 16, 320, 'px')
        self._height = number_field('Высота экрана', 240, 16, 320, 'px')
        self._udp = ft.Switch(label='Быстрая передача по UDP')

        self._max_side = ft.Dropdown(
            label='Чёткость картинки', border=input_border(), expand=True,
            options=[ft.DropdownOption(key=str(side), text=text) for side, text in MAX_SIDES.items()])
        self._quality = number_field('Качество сжатия JPEG', DEFAULT_QUALITY, 30, 95, '%')

        self._gamma = ft.Slider(min=0.5, max=2.5, divisions=20, on_change=self._gamma_changed, expand=True)
        self._gamma_label = ft.Text(width=40, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.RIGHT)
        self._target_fps = number_field('Желаемая частота', 15, 1, 60, 'к/с', integer=False)
        self._threshold = number_field('Допустимое огрубление цвета', 30, 0, 765,
                                       helper='Больше — плавнее видео, меньше — точнее цвет')

        self._exporter_port = number_field('Порт метрик', 8000, 0, 65535, helper='0 — отключить')
        self._exporter_chip = StatusChip()

        def cells(*fields):
            return ft.ResponsiveRow([ft.Container(field, col={'xs': 12, 'sm': 12 // len(fields)}) for field in fields],
                                    spacing=14, run_spacing=14)

        self._size_cells = cells(self._width, self._height)
        self._phone_cells = cells(ft.Row([self._max_side]), self._quality)
        self._phone_note = ft.Text('Меньше чёткость и качество — плавнее на слабом Wi-Fi и старых телефонах.',
                                   size=12, color=MUTED)
        self._forget = ft.OutlinedButton('Забыть телефон', icon=ft.Icons.LINK_OFF, on_click=self._ask_forget)
        super().__init__([
            heading('Настройки', 'Сохраняются в config.yaml'),
            card(ft.Column([cells(self._name, self._port), self._size_cells, self._udp,
                            self._phone_cells, self._phone_note, self._forget], spacing=14, tight=True), 'Дисплей'),
            card(ft.Column([
                ft.Row([ft.Text('Гамма'), self._gamma, self._gamma_label], spacing=10),
                ft.Text('1.0 — цвета как есть. Больше — темнее, меньше — светлее.', size=12, color=MUTED),
                cells(self._target_fps, self._threshold),
            ], spacing=14, tight=True), 'Качество изображения'),
            card(ft.ResponsiveRow([ft.Container(self._exporter_port, col={'xs': 12, 'sm': 6})]),
                 'Метрики Prometheus', 'Для Grafana и других систем наблюдения', trailing=self._exporter_chip),
            ft.Row([ft.FilledButton('Сохранить', icon=ft.Icons.SAVE, on_click=self._save),
                    ft.TextButton('Отменить изменения', on_click=self._reset)], spacing=12),
            ft.Text(f'Файл настроек: {manager.config_path}', size=12, color=MUTED, selectable=True),
        ], spacing=18, scroll=ft.ScrollMode.AUTO, expand=True)
        self.load()

    def load(self):
        config = self._manager.configs[self.index]
        phone = is_phone(config)
        for control in (self._port, self._size_cells, self._udp, self._threshold):
            control.visible = not phone
        for control in (self._phone_cells, self._phone_note, self._forget):
            control.visible = phone
        side = config.get('phone_max_side', DEFAULT_MAX_SIDE)
        self._max_side.value = str(min(MAX_SIDES, key=lambda option: abs(option - side)))
        self._name.value = config['name']
        self._name.error = None
        self._udp.value = config.get('udp_enabled', True)
        self._gamma.value = min(2.5, max(0.5, config.get('gamma', 1.0)))
        self._gamma_label.value = f'{self._gamma.value:.1f}'
        for field, value in ((self._port, config.get('esp32_port', 0)), (self._quality, config.get('jpeg_quality', DEFAULT_QUALITY)),
                             (self._width, config['target_width']),
                             (self._height, config['target_height']), (self._target_fps, config.get('target_fps', 15)),
                             (self._threshold, config.get('max_dirty_rect_threshold', 30)),
                             (self._exporter_port, self._manager.exporter_port or 0)):
            field.value = f'{value:g}'
            field.error = None
        self._show_exporter_status()

    def _show_exporter_status(self):
        if self._manager.exporter_active:
            self._exporter_chip.set('Работает', SUCCESS)
        elif self._manager.exporter_error:
            self._exporter_chip.set('Порт занят', ERROR)
        else:
            self._exporter_chip.set('Отключены', NEUTRAL)

    async def refresh(self):
        self._show_exporter_status()
        self._exporter_chip.update()

    def _gamma_changed(self, _):
        self._gamma_label.value = f'{self._gamma.value:.1f}'
        self._gamma_label.update()

    def _reset(self, _):
        self.load()
        self.update()

    def _ask_forget(self, _):
        name = self._manager.configs[self.index]['name']

        async def forget(_):
            self.page.pop_dialog()
            try:
                await asyncio.to_thread(self._manager.remove_phone, self.index)
            except (OSError, ValueError) as error:
                show_message(self.page, f'Не удалось забыть телефон: {error}', error=True)
                return
            self._on_removed()

        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text(f'Забыть «{name}»?'),
            content=ft.Text('Его настройки удалятся. Чтобы подключить телефон снова, понадобится новое разрешение.'),
            actions=[ft.TextButton('Отмена', on_click=lambda _: self.page.pop_dialog()),
                     ft.FilledButton('Забыть', on_click=forget)]))

    async def _save(self, _):
        name = self._name.value.strip()
        self._name.error = None if name else 'Введите название'
        values = {
            'name': name,
            'gamma': round(self._gamma.value, 1),
            'target_fps': read_number(self._target_fps),
        }
        if is_phone(self._manager.configs[self.index]):
            values.update(phone_max_side=int(self._max_side.value), jpeg_quality=read_number(self._quality))
        else:
            values.update(esp32_port=read_number(self._port), target_width=read_number(self._width),
                          target_height=read_number(self._height), udp_enabled=self._udp.value,
                          max_dirty_rect_threshold=read_number(self._threshold))
        exporter_port = read_number(self._exporter_port)
        if exporter_port and exporter_port == values.get('esp32_port'):
            self._exporter_port.error = 'Порт уже занят платой'
            exporter_port = None
        self.update()
        if not name or exporter_port is None or None in values.values():
            show_message(self.page, 'Проверьте выделенные поля', error=True)
            return

        try:
            await asyncio.to_thread(self._manager.update_display, values, self.index)
            await asyncio.to_thread(self._manager.set_exporter_port, exporter_port)
        except (OSError, ValueError) as error:
            show_message(self.page, f'Не удалось сохранить: {error}', error=True)
            return
        self.load()
        self.update()
        self._on_saved()
        show_message(self.page, 'Настройки сохранены')
