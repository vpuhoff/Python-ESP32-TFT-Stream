# Сборка PyInstaller. Запускайте через build.py: он готовит окружение и клиент Flet.
import os

from PyInstaller.utils.hooks import collect_data_files

flet_client = os.environ['FLET_CLIENT_DIR']
excludes = ['tkinter', 'matplotlib', 'pandas', 'pytest', 'IPython', 'cv2']

app = Analysis(['app.py'], excludes=excludes, datas=[
    ('assets', 'assets'),
    ('web', 'web'),
    ('config.yaml', '.'),
    (flet_client, 'flet_client'),
    *collect_data_files('flet'),
])
# Настройки кладутся как образец: рабочий config.yaml появится рядом с exe при первом запуске
app.datas = [('config.default.yaml', source, kind) if name == 'config.yaml' else (name, source, kind)
             for name, source, kind in app.datas]
# Библиотеки клиента Flet нужны только в его папке, второй раз в корень их не кладём
client_root = os.path.normcase(os.path.abspath(flet_client))
app.binaries = [item for item in app.binaries if item[0].startswith('flet_client')
                or not os.path.normcase(os.path.abspath(item[1])).startswith(client_root)]
server = Analysis(['server.py'], excludes=excludes + ['flet', 'flet_desktop'])

app_exe = EXE(PYZ(app.pure), app.scripts, exclude_binaries=True, name='DisplayHub',
              icon='assets/icon.ico', console=False, upx=False)
server_exe = EXE(PYZ(server.pure), server.scripts, exclude_binaries=True, name='DisplayHubServer',
                 icon='assets/icon.ico', console=True, upx=False)

COLLECT(app_exe, app.binaries, app.datas, server_exe, server.binaries, server.datas,
        name='DisplayHub', upx=False)
