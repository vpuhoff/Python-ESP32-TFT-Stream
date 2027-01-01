# android/build.py
"""
Собирает dist/DisplayHub.apk. Нужны только JDK 17+ и Android SDK, Gradle не используется.

SDK берётся из ANDROID_HOME, ANDROID_SDK_ROOT или из аргумента: python android/build.py P:\\AndroidSDK
Компоненты SDK: platforms;android-24, platforms;android-35 и любые build-tools от 34.
Код компилируется с библиотекой Android 7: вызов, которого там нет, остановит сборку.

Ключ подписи создаётся при первой сборке в android/signing.p12. Обновление ставится поверх
старой версии, только если подписано тем же ключом, поэтому файл стоит сохранить.
"""
import os
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORK = os.path.join(ROOT, 'build', 'android')
OUTPUT = os.path.join(ROOT, 'dist', 'DisplayHub.apk')
KEYSTORE = os.path.join(HERE, 'signing.p12')
KEY_PASSWORD = os.environ.get('DISPLAYHUB_KEY_PASSWORD', 'displayhub')
MIN_SDK = 24
TARGET_SDK = 35
VERSION_CODE = 5
VERSION_NAME = '1.2.2'


def run(*command):
    subprocess.run([str(part) for part in command], check=True)


def find_tool(folder, name):
    for extension in ('.exe', '.bat', ''):
        path = os.path.join(folder, name + extension)
        if os.path.isfile(path):
            return path
    sys.exit(f'Не найден {name} в {folder}')


def find_sdk():
    for path in (*sys.argv[1:2], os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT')):
        if path and os.path.isdir(os.path.join(path, 'platforms')):
            return path
    sys.exit('Android SDK не найден, передайте путь: python android/build.py ПУТЬ_К_SDK')


def find_build_tools(sdk):
    folder = os.path.join(sdk, 'build-tools')
    versions = [name for name in os.listdir(folder) if name.replace('.', '').isdigit() and int(name.split('.')[0]) >= 34]
    if not versions:
        sys.exit('Нужны build-tools 34 или новее')
    return os.path.join(folder, max(versions, key=lambda name: [int(part) for part in name.split('.')]))


def find_platform(sdk, level):
    path = os.path.join(sdk, 'platforms', f'android-{level}', 'android.jar')
    if not os.path.isfile(path):
        sys.exit(f'Нужен компонент SDK platforms;android-{level}')
    return path


def files_in(folder, extension):
    return [os.path.join(path, name) for path, _, names in os.walk(folder) for name in names if name.endswith(extension)]


def main():
    sdk = find_sdk()
    tools = find_build_tools(sdk)
    java_home = os.environ.get('JAVA_HOME')
    java_bin = os.path.join(java_home, 'bin') if java_home else os.path.dirname(shutil.which('javac') or '')
    library = find_platform(sdk, MIN_SDK)
    resources_library = find_platform(sdk, TARGET_SDK)

    shutil.rmtree(WORK, ignore_errors=True)
    for name in ('generated', 'classes', 'dex'):
        os.makedirs(os.path.join(WORK, name))
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)

    aapt2 = find_tool(tools, 'aapt2')
    resources = os.path.join(WORK, 'resources.zip')
    unsigned = os.path.join(WORK, 'unsigned.apk')
    run(aapt2, 'compile', '--dir', os.path.join(HERE, 'res'), '-o', resources)
    run(aapt2, 'link', '-o', unsigned, '-I', resources_library, '--manifest', os.path.join(HERE, 'AndroidManifest.xml'),
        '--java', os.path.join(WORK, 'generated'), '--min-sdk-version', MIN_SDK, '--target-sdk-version', TARGET_SDK,
        '--version-code', VERSION_CODE, '--version-name', VERSION_NAME, resources)

    run(find_tool(java_bin, 'javac'), '-encoding', 'UTF-8', '-source', '8', '-target', '8', '-Xlint:all,-options',
        '-bootclasspath', os.pathsep.join([library, os.path.join(tools, 'core-lambda-stubs.jar')]),
        '-d', os.path.join(WORK, 'classes'),
        *files_in(os.path.join(HERE, 'src'), '.java'), *files_in(os.path.join(WORK, 'generated'), '.java'))
    run(find_tool(tools, 'd8'), '--release', '--min-api', MIN_SDK, '--lib', library,
        '--output', os.path.join(WORK, 'dex'), *files_in(os.path.join(WORK, 'classes'), '.class'))
    with zipfile.ZipFile(unsigned, 'a', zipfile.ZIP_DEFLATED) as apk:
        apk.write(os.path.join(WORK, 'dex', 'classes.dex'), 'classes.dex')

    if not os.path.exists(KEYSTORE):
        run(find_tool(java_bin, 'keytool'), '-genkeypair', '-keystore', KEYSTORE, '-storetype', 'PKCS12',
            '-storepass', KEY_PASSWORD, '-alias', 'displayhub', '-keyalg', 'RSA', '-keysize', '3072',
            '-validity', '10000', '-dname', 'CN=Display Hub')
    aligned = os.path.join(WORK, 'aligned.apk')
    run(find_tool(tools, 'zipalign'), '-f', '-p', '4', unsigned, aligned)
    run(find_tool(tools, 'apksigner'), 'sign', '--ks', KEYSTORE, '--ks-pass', f'pass:{KEY_PASSWORD}',
        '--min-sdk-version', MIN_SDK, '--v4-signing-enabled', 'false', '--out', OUTPUT, aligned)
    print(f'Готово: {OUTPUT} ({os.path.getsize(OUTPUT) // 1024} КБ)')


if __name__ == '__main__':
    main()
