# virtual_desktop.py
"""
Перенос окон на отдельный рабочий стол Windows и обратно, без переключения экрана.

Чужие окна переносит только недокументированный интерфейс Windows, он меняется от сборки
к сборке, поэтому любая ошибка здесь означает «функция недоступна», а не сбой программы.
"""
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

DESKTOP_NAME = 'Display Hub'

_executor = None  # объекты COM привязаны к потоку, поэтому вся работа с ними идёт в одном
_executor_lock = threading.Lock()


def _reconnect():
    """После перезапуска Проводника старые объекты COM не работают."""
    from pyvda import pyvda as module
    from pyvda.utils import Managers
    module.managers = Managers()


def _call(function, *args):
    """Выполняет function(pyvda, *args) в потоке COM; при сбое подключается заново и повторяет."""
    global _executor
    if sys.platform != 'win32':
        raise OSError('рабочие столы есть только в Windows')

    def run():
        import pyvda
        try:
            return function(pyvda, *args)
        except Exception:
            _reconnect()
            return function(pyvda, *args)

    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(1, thread_name_prefix='VirtualDesktop')
    try:
        return _executor.submit(run).result(timeout=5)
    except Exception as error:
        raise OSError(f'Windows не дала управлять рабочими столами ({type(error).__name__})') from error


def _find_desktop(pyvda):
    return next((desktop for desktop in pyvda.get_virtual_desktops() if desktop.name == DESKTOP_NAME), None)


def _is_elsewhere(pyvda, handle):
    try:
        desktop_id = pyvda.AppView(handle).desktop_id
    except Exception:  # у служебных окон стола нет
        return False
    return (desktop_id != pyvda.VirtualDesktop.current().id
            and any(desktop.id == desktop_id for desktop in pyvda.get_virtual_desktops()))


def is_elsewhere(handle):
    """Окно лежит на другом рабочем столе."""
    try:
        return _call(_is_elsewhere, handle)
    except OSError:
        return False


def _hide(pyvda, handle):
    desktop = _find_desktop(pyvda)
    if desktop is None or desktop.id == pyvda.VirtualDesktop.current().id:
        desktop = pyvda.VirtualDesktop.create()
        desktop.rename(DESKTOP_NAME)
    pyvda.AppView(handle).move(desktop)


def hide(handle):
    """Убирает окно на стол Display Hub; если такого стола нет, создаёт его."""
    _call(_hide, handle)


def _restore(pyvda, handle):
    current = pyvda.VirtualDesktop.current()
    pyvda.AppView(handle).move(current)
    desktop = _find_desktop(pyvda)
    if desktop is not None and desktop.id != current.id and not desktop.apps_by_z_order(include_pinned=False):
        desktop.remove(current)


def restore(handle):
    """Возвращает окно на текущий стол. Опустевший стол Display Hub удаляется."""
    _call(_restore, handle)
