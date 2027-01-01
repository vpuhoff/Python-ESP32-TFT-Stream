# ui/display_bar.py
"""Переключатель дисплеев и запросы телефонов на подключение."""
import asyncio

import flet as ft

from phone_pipeline import is_phone
from ui.components import BORDER, ERROR, INFO, MUTED, NEUTRAL, SUCCESS, SURFACE, WARNING, show_message

STATE_COLORS = {'connected': SUCCESS, 'waiting': WARNING, 'error': ERROR}


class DisplayBar(ft.Row):
    def __init__(self, manager, on_select):
        self.index = 0
        self._manager = manager
        self._on_select = on_select
        self._dots = []
        super().__init__(spacing=10, run_spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self.rebuild()

    def rebuild(self):
        self._dots = [ft.Container(width=8, height=8, border_radius=4, bgcolor=NEUTRAL) for _ in self._manager.configs]
        self.controls = [self._build_item(index, config) for index, config in enumerate(self._manager.configs)]
        self.controls.append(ft.TextButton('Добавить телефон', icon=ft.Icons.ADD, on_click=self._show_help))

    def _build_item(self, index, config):
        selected = index == self.index
        return ft.Container(
            ft.Row([
                ft.Icon(ft.Icons.PHONE_ANDROID if is_phone(config) else ft.Icons.DEVELOPER_BOARD, size=16,
                        color=INFO if selected else MUTED),
                ft.Text(config['name'], size=13, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
                        weight=ft.FontWeight.W_600 if selected else ft.FontWeight.NORMAL),
                self._dots[index],
            ], spacing=8, tight=True),
            padding=ft.Padding.symmetric(horizontal=14, vertical=8), border_radius=20, ink=True,
            bgcolor=ft.Colors.with_opacity(0.14, INFO) if selected else SURFACE,
            border=ft.Border.all(1, INFO if selected else BORDER), on_click=lambda _: self._on_select(index))

    def refresh(self):
        changed = False
        for index, dot in enumerate(self._dots):
            status = self._manager.status(index)
            color = STATE_COLORS[status.state] if status else NEUTRAL
            if dot.bgcolor != color:
                dot.bgcolor = color
                changed = True
        if changed and self.visible:
            self.update()

    def _show_help(self, _):
        error = self._manager.phones_error
        steps = ('Скопируйте на телефон файл DisplayHub.apk и откройте его там. Подойдёт Android 7 и новее.',
                 'Подключите телефон к той же сети, что и этот ПК, и откройте приложение.',
                 'Здесь появится запрос с кодом. Если код совпадает с кодом на телефоне, нажмите «Разрешить».')
        content = [ft.Text(f'{number}. {text}') for number, text in enumerate(steps, 1)]
        if error:
            content.insert(0, ft.Text(f'Телефоны сейчас не смогут подключиться: {error}', color=ERROR))
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text('Телефон как дисплей'),
            content=ft.Container(ft.Column(content, spacing=12, tight=True), width=460),
            actions=[ft.FilledButton('Понятно', on_click=lambda _: self.page.pop_dialog())]))


class PhoneRequests(ft.Column):
    """Появляется, когда незнакомый телефон просит разрешения."""

    def __init__(self, manager, on_approved):
        self._manager = manager
        self._on_approved = on_approved
        self._shown = []
        super().__init__(spacing=10, tight=True, visible=False)

    def refresh(self):
        pending = self._manager.pending_phones()
        if pending == self._shown:
            return
        self._shown = pending
        self.controls = [self._build_request(connection) for connection in pending]
        self.visible = bool(pending)
        self.page.update()

    def _build_request(self, connection):
        async def approve(_):
            try:
                index = await asyncio.to_thread(self._manager.approve_phone, connection)
            except (OSError, ValueError) as error:
                show_message(self.page, f'Не удалось добавить телефон: {error}', error=True)
                return
            self._on_approved(index)

        async def reject(_):
            await asyncio.to_thread(self._manager.reject_phone, connection)

        return ft.Container(ft.Row([
            ft.Icon(ft.Icons.PHONE_ANDROID, color=INFO),
            ft.Column([
                ft.Text(f'{connection.name} хочет стать дисплеем', weight=ft.FontWeight.W_600),
                ft.Text(f'{connection.address} · на телефоне должен быть код {connection.code}', size=12, color=MUTED),
            ], spacing=2, tight=True, expand=True),
            ft.TextButton('Отклонить', on_click=reject),
            ft.FilledButton('Разрешить', on_click=approve),
        ], spacing=14), padding=16, border_radius=16, bgcolor=ft.Colors.with_opacity(0.12, INFO),
            border=ft.Border.all(1, INFO))
