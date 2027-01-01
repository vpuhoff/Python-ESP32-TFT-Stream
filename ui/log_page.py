# ui/log_page.py
"""Журнал событий сервера."""
import time

import flet as ft

from event_log import EVENT_LOG
from ui.components import BORDER, ERROR, INFO, MUTED, NEUTRAL, SURFACE, WARNING, heading, input_border

LEVELS = {
    'DEBUG': (0, 'Подробно', NEUTRAL),
    'INFO': (1, 'Событие', INFO),
    'WARN': (2, 'Внимание', WARNING),
    'ERROR': (3, 'Ошибка', ERROR),
}
FILTERS = {'INFO': 'Все события', 'WARN': 'Предупреждения и ошибки', 'ERROR': 'Только ошибки', 'DEBUG': 'Подробный журнал'}


class LogPage(ft.Column):
    def __init__(self):
        self._shown_version = None
        self._filter = ft.Dropdown(
            label='Показывать', value='INFO', width=270, border=input_border(),
            options=[ft.DropdownOption(key=key, text=text) for key, text in FILTERS.items()],
            on_select=self._changed)
        self._auto_scroll = ft.Switch(label='Прокручивать к новым', value=True, on_change=self._changed)
        self._count = ft.Text(size=12, color=MUTED)
        self._list = ft.ListView(expand=True, spacing=0, auto_scroll=True)
        self._empty = ft.Container(ft.Text('Пока ничего не произошло', color=MUTED),
                                   alignment=ft.Alignment.CENTER, padding=40)
        super().__init__([
            heading('Журнал', 'Подключения, смена настроек и ошибки'),
            ft.Row([self._filter, self._auto_scroll, self._count,
                    ft.TextButton('Очистить', icon=ft.Icons.DELETE_SWEEP, on_click=self._clear)],
                   spacing=20, run_spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Container(ft.Stack([self._empty, self._list], fit=ft.StackFit.EXPAND), expand=True, bgcolor=SURFACE,
                         border=ft.Border.all(1, BORDER), border_radius=16,
                         clip_behavior=ft.ClipBehavior.ANTI_ALIAS, padding=ft.Padding.symmetric(vertical=6)),
        ], spacing=18, expand=True)

    async def refresh(self):
        version = EVENT_LOG.version
        if version == self._shown_version:
            return
        self._shown_version = version
        minimum = LEVELS[self._filter.value][0]
        entries = [entry for entry in EVENT_LOG.entries() if LEVELS.get(entry.level, LEVELS['INFO'])[0] >= minimum]
        self._list.auto_scroll = self._auto_scroll.value
        self._list.controls = [self._build_row(entry) for entry in entries]
        self._empty.visible = not entries
        self._count.value = f'Записей: {len(entries)}'
        self.update()

    @staticmethod
    def _build_row(entry):
        _, label, color = LEVELS.get(entry.level, LEVELS['INFO'])
        return ft.Container(ft.Row([
            ft.Text(time.strftime('%H:%M:%S', time.localtime(entry.timestamp)), size=12, color=MUTED, width=60),
            ft.Container(ft.Text(label, size=11, color=color, weight=ft.FontWeight.W_600), width=84,
                         alignment=ft.Alignment.CENTER, padding=ft.Padding.symmetric(vertical=3),
                         bgcolor=ft.Colors.with_opacity(0.14, color), border_radius=6),
            ft.Text(entry.source, size=12, color=MUTED, width=130, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
            ft.Text(entry.message, size=13, expand=True, selectable=True),
        ], spacing=14, vertical_alignment=ft.CrossAxisAlignment.START),
            padding=ft.Padding.symmetric(horizontal=16, vertical=7))

    async def _changed(self, _):
        self._shown_version = None
        await self.refresh()

    async def _clear(self, _):
        EVENT_LOG.clear()
        await self.refresh()
