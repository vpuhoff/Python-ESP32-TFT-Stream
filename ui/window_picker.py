# ui/window_picker.py
"""Диалог выбора окна для захвата: поиск, список открытых окон с миниатюрами."""
import asyncio

import flet as ft

from ui.components import BORDER, MUTED, SURFACE, image_bytes, input_border
from window_capture import grab_window, list_windows

THUMBNAIL_SIZE = (112, 64)


def _thumbnail(handle):
    try:
        image = grab_window(handle)
    except Exception:  # окно могло закрыться во время снимка
        return None
    if image is None:
        return None
    image.thumbnail((THUMBNAIL_SIZE[0] * 2, THUMBNAIL_SIZE[1] * 2))
    return image_bytes(image)


class WindowPicker(ft.AlertDialog):
    def __init__(self, on_pick):
        self._on_pick = on_pick  # async-функция, получает WindowInfo
        self._rows = []          # (окно, строка списка)
        self._search = ft.TextField(hint_text='Название окна или программы', prefix_icon=ft.Icons.SEARCH,
                                    autofocus=True, expand=True, dense=True, border=input_border(), on_change=self._filter)
        self._list = ft.ListView(expand=True, spacing=6)
        self._empty = ft.Container(ft.Text('Подходящих окон нет', color=MUTED),
                                   alignment=ft.Alignment.CENTER, padding=30, visible=False)
        super().__init__(
            bgcolor=SURFACE,
            title=ft.Text('Выберите окно', size=20, weight=ft.FontWeight.W_600),
            content=ft.Container(ft.Column([
                ft.Row([self._search,
                        ft.IconButton(ft.Icons.REFRESH, tooltip='Обновить список', on_click=self.refresh)]),
                self._empty,
                self._list,
            ], spacing=12), width=600, height=420),
            actions=[ft.TextButton('Отмена', on_click=self._close)],
        )

    async def refresh(self, _=None):
        own_title = self.page.title
        windows = [window for window in await asyncio.to_thread(list_windows)
                   if not (window.title == own_title and window.process in ('flet.exe', 'python.exe'))]
        self._rows = [(window, self._build_row(window)) for window in windows]
        self._list.controls = [row for _, row in self._rows]
        self._filter()
        for window, row in self._rows:
            if window.minimized or window.elsewhere:
                continue  # на экране их нет, снимать нечего
            data = await asyncio.to_thread(_thumbnail, window.handle)
            if data and self.open:
                row.data.content = ft.Image(src=data, fit=ft.BoxFit.CONTAIN)
                row.data.update()

    def _build_row(self, window):
        preview = ft.Container(ft.Icon(ft.Icons.WINDOW, color=MUTED), width=THUMBNAIL_SIZE[0],
                               height=THUMBNAIL_SIZE[1], bgcolor='#0B0D11', border_radius=8,
                               alignment=ft.Alignment.CENTER, clip_behavior=ft.ClipBehavior.HARD_EDGE)
        note = window.process or 'Неизвестная программа'
        if window.minimized:
            note += ' · свёрнуто'
        if window.elsewhere:
            note += ' · на другом рабочем столе'

        async def pick(_):
            self.page.pop_dialog()
            await self._on_pick(window)

        return ft.Container(
            ft.Row([preview, ft.Column([
                ft.Text(window.title, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS, weight=ft.FontWeight.W_500),
                ft.Text(note, size=12, color=MUTED),
            ], spacing=2, tight=True, expand=True)], spacing=14),
            padding=8, border_radius=12, border=ft.Border.all(1, BORDER), ink=True, on_click=pick,
            opacity=0.6 if window.minimized else 1, data=preview)

    def _filter(self, _=None):
        query = (self._search.value or '').strip().casefold()
        for window, row in self._rows:
            row.visible = query in f'{window.title} {window.process}'.casefold()
        self._empty.visible = not any(row.visible for _, row in self._rows)
        self.update()

    def _close(self, _):
        self.page.pop_dialog()
