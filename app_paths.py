# app_paths.py
"""Где искать файлы: при запуске из исходников и из собранного exe."""
import os
import shutil
import sys

FROZEN = getattr(sys, 'frozen', False)
# Файлы программы: рядом с исходниками, а в сборке в папке _internal
RESOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
# Файлы пользователя: в сборке рядом с exe, чтобы настройки было легко найти
USER_DIR = os.path.dirname(sys.executable) if FROZEN else RESOURCE_DIR
ASSETS_DIR = os.path.join(RESOURCE_DIR, 'assets')


def config_path():
    """Путь к config.yaml. Собранная программа при первом запуске создаёт его из образца."""
    path = os.environ.get('APP_CONFIG_FILE')
    if path:
        return path
    path = os.path.join(USER_DIR, 'config.yaml')
    if FROZEN and not os.path.exists(path):
        shutil.copyfile(os.path.join(RESOURCE_DIR, 'config.default.yaml'), path)
    return path


def use_bundled_flet_client():
    """В сборке берёт оконный клиент Flet из папки программы, а не из интернета."""
    if FROZEN:
        os.environ.setdefault('FLET_VIEW_PATH', os.path.join(RESOURCE_DIR, 'flet_client'))
