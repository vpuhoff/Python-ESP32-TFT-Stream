# app.py
"""Display Hub: приложение для управления трансляцией на дисплеи ESP32 и телефоны."""
import asyncio
import multiprocessing
import os
import traceback

import app_paths

app_paths.use_bundled_flet_client()

import flet as ft

from event_log import EVENT_LOG
from pipeline_manager import PipelineManager
from ui.components import BACKGROUND, BORDER, ERROR, build_theme
from ui.display_bar import DisplayBar, PhoneRequests
from ui.display_page import DisplayPage
from ui.log_page import LogPage
from ui.settings_page import SettingsPage

REFRESH_INTERVAL = 0.25


class DisplayHub:
    def __init__(self, page, manager):
        self.page = page
        self.manager = manager
        self.display_page = DisplayPage(manager)
        self.log_page = LogPage()
        self.settings_page = SettingsPage(manager, on_saved=self._settings_saved,
                                          on_removed=lambda: self.select_display(0))
        self.requests = PhoneRequests(manager, on_approved=self._phone_approved)
        self.display_bar = DisplayBar(manager, on_select=self.select_display)
        self.pages = [self.display_page, self.log_page, self.settings_page]
        self.current = 0
        self._closing = False

        self.rail = ft.NavigationRail(
            selected_index=0, label_type=ft.NavigationRailLabelType.ALL, bgcolor=BACKGROUND, min_width=92,
            destinations=[
                ft.NavigationRailDestination(icon=ft.Icons.SMART_DISPLAY_OUTLINED,
                                             selected_icon=ft.Icons.SMART_DISPLAY, label='Дисплей'),
                ft.NavigationRailDestination(icon=ft.Icons.EVENT_NOTE_OUTLINED,
                                             selected_icon=ft.Icons.EVENT_NOTE, label='Журнал'),
                ft.NavigationRailDestination(icon=ft.Icons.TUNE, label='Настройки'),
            ],
            on_change=self._navigate)
        self.body = ft.Container(self.pages[0], expand=True)
        self.content = ft.Container(ft.Column([self.requests, self.display_bar, self.body], spacing=18),
                                    expand=True, padding=24)

    def build(self):
        page = self.page
        page.title = 'Display Hub'
        page.theme_mode = ft.ThemeMode.DARK
        page.theme = page.dark_theme = build_theme()
        page.bgcolor = BACKGROUND
        page.padding = 0
        page.window.width, page.window.height = 1000, 860
        page.window.min_width, page.window.min_height = 620, 520
        page.window.icon = os.path.join(app_paths.ASSETS_DIR, 'icon.ico')
        page.window.prevent_close = True
        page.window.on_event = self._window_event
        page.add(ft.Row([self.rail, ft.VerticalDivider(width=1, color=BORDER), self.content], spacing=0, expand=True,
                        vertical_alignment=ft.CrossAxisAlignment.STRETCH))
        page.run_task(self._refresh_loop)

    def show(self, index):
        self.current = self.rail.selected_index = index
        if self.pages[index] is self.settings_page:
            self.settings_page.load()
        self.body.content = self.pages[index]
        self.display_bar.visible = self.pages[index] is not self.log_page
        self.page.update()

    def select_display(self, index):
        self.display_page.index = self.settings_page.index = self.display_bar.index = index
        self.display_page.load()
        self.settings_page.load()
        self.display_bar.rebuild()
        self.page.update()

    def _settings_saved(self):
        self.display_page.load()
        self.display_bar.rebuild()

    def _phone_approved(self, index):
        self.select_display(index)
        self.show(0)

    def _navigate(self, _):
        self.show(self.rail.selected_index)

    async def _refresh_loop(self):
        last_error = None
        while not self._closing:
            try:
                self.requests.refresh()
                self.display_bar.refresh()
                await self.pages[self.current].refresh()
                last_error = None
            except Exception as error:  # сбой обновления не должен останавливать интерфейс
                if repr(error) != last_error:
                    last_error = repr(error)
                    traceback.print_exc()
            await asyncio.sleep(REFRESH_INTERVAL)

    async def _window_event(self, event):
        if event.type == ft.WindowEventType.CLOSE:
            self._closing = True
            await asyncio.to_thread(self.manager.shutdown)
            await self.page.window.destroy()


def main(page):
    config_path = 'config.yaml'
    try:
        config_path = app_paths.config_path()
        manager = PipelineManager(config_path)
        if not manager.configs:
            raise ValueError('в файле нет ни одного дисплея (раздел pipelines)')
    except Exception as error:
        page.title = 'Display Hub'
        page.theme_mode = ft.ThemeMode.DARK
        page.add(ft.Text('Не удалось прочитать настройки', size=22),
                 ft.Text(f'{config_path}\n{error}', color=ERROR, selectable=True))
        return None

    hub = DisplayHub(page, manager)
    hub.build()
    EVENT_LOG.add('INFO', 'Приложение', 'Display Hub запущен')
    page.run_thread(manager.start_exporter)
    page.run_thread(manager.start_all)
    return hub


if __name__ == '__main__':
    multiprocessing.freeze_support()  # иначе в exe дочерний процесс py-cpuinfo запустит вторую копию программы
    ft.run(main, assets_dir=app_paths.ASSETS_DIR)
