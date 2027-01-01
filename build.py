# build.py
"""Сборка Display Hub для Windows: python build.py

Результат: папка dist/DisplayHub и архив dist/DisplayHub-windows.zip.
Нужен Python 3.12. Зависимости ставятся в отдельное окружение build/venv.
"""
import os
import shutil
import subprocess
import sys
import venv

ROOT = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(ROOT, 'build', 'venv')
PYTHON = os.path.join(VENV, 'Scripts', 'python.exe')
OUTPUT = os.path.join(ROOT, 'dist', 'DisplayHub')
CONFIG = os.path.join(OUTPUT, 'config.yaml')
ANDROID_APP = os.path.join(ROOT, 'dist', 'DisplayHub.apk')  # собирает android/build.py
PYINSTALLER = 'pyinstaller==6.22.3'


def run(*args, **kwargs):
    return subprocess.run([PYTHON, *args], cwd=ROOT, check=True, **kwargs)


def check_not_running():
    for name in ('DisplayHub.exe', 'DisplayHubServer.exe'):
        path = os.path.join(OUTPUT, name)
        if os.path.exists(path):
            try:
                open(path, 'r+b').close()
            except PermissionError:
                sys.exit(f'Закройте {name}: он запущен из папки dist, и его нельзя заменить.')


def main():
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 12):
        sys.exit('Сборка работает только в Windows с Python 3.12.')
    check_not_running()

    if not os.path.exists(PYTHON):
        print('[1/4] Создаю окружение для сборки', flush=True)
        venv.create(VENV, with_pip=True)
    print('[2/4] Ставлю зависимости', flush=True)
    run('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '-r', 'requirements.txt', PYINSTALLER)

    print('[3/4] Собираю программу', flush=True)
    client = run('-c', 'import flet_desktop; print(flet_desktop.ensure_client_cached() / "flet")',
                 stdout=subprocess.PIPE, text=True, encoding='utf-8',
                 env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}).stdout.strip().splitlines()[-1]
    if not os.path.exists(os.path.join(client, 'flet.exe')):
        sys.exit(f'Не найден клиент Flet: {client}')

    # PyInstaller очищает папку, поэтому настройки собранной программы возвращаем на место
    saved_config = None
    if os.path.exists(CONFIG):
        with open(CONFIG, 'rb') as file:
            saved_config = file.read()
    try:
        run('-m', 'PyInstaller', '--noconfirm', '--clean', '--log-level', 'WARN',
            '--workpath', os.path.join('build', 'pyinstaller'), '--distpath', 'dist', 'display_hub.spec',
            env={**os.environ, 'FLET_CLIENT_DIR': client})
        if os.path.exists(ANDROID_APP):
            shutil.copy(ANDROID_APP, OUTPUT)
        print('[4/4] Упаковываю архив', flush=True)
        shutil.make_archive(OUTPUT + '-windows', 'zip', os.path.dirname(OUTPUT), os.path.basename(OUTPUT))
    finally:
        if saved_config is not None:
            os.makedirs(OUTPUT, exist_ok=True)
            with open(CONFIG, 'wb') as file:
                file.write(saved_config)
    print(f'Готово: {OUTPUT}')


if __name__ == '__main__':
    main()
