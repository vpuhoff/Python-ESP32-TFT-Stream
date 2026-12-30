# ui/components.py
"""Общие цвета и элементы интерфейса."""
import io

import flet as ft

SUCCESS = '#5BD18B'
WARNING = '#F5C451'
ERROR = '#FF7A70'
INFO = '#7FB2FF'
NEUTRAL = '#9AA0AE'
BORDER = '#2C303A'
SURFACE = '#171A21'
BACKGROUND = '#101217'
MUTED = '#9AA0AE'


def build_theme():
    return ft.Theme(color_scheme_seed='#7FA6FF')


def input_border():
    return ft.OutlineInputBorder(side=ft.BorderSide(1, BORDER), border_radius=10)


def heading(text, subtitle=None):
    controls = [ft.Text(text, size=24, weight=ft.FontWeight.W_600)]
    if subtitle:
        controls.append(ft.Text(subtitle, size=13, color=MUTED))
    return ft.Column(controls, spacing=2, tight=True)


def card(content, title=None, subtitle=None, trailing=None, padding=20):
    if title:
        texts = [ft.Text(title, size=16, weight=ft.FontWeight.W_600)]
        if subtitle:
            texts.append(ft.Text(subtitle, size=12, color=MUTED))
        header = [ft.Column(texts, spacing=2, tight=True, expand=True)]
        if trailing:
            header.append(trailing)
        content = ft.Column([ft.Row(header), content], spacing=16, tight=True)
    return ft.Container(content, padding=padding, bgcolor=SURFACE, border_radius=16,
                        border=ft.Border.all(1, BORDER))


class StatusChip(ft.Container):
    """Цветная метка с точкой."""

    def __init__(self, text='', color=NEUTRAL):
        self._dot = ft.Container(width=8, height=8, border_radius=4)
        self._label = ft.Text(size=12, weight=ft.FontWeight.W_600)
        super().__init__(ft.Row([self._dot, self._label], spacing=8, tight=True),
                         padding=ft.Padding.symmetric(horizontal=12, vertical=6), border_radius=20)
        self.set(text, color)

    def set(self, text, color):
        self._label.value = text
        self._label.color = color
        self._dot.bgcolor = color
        self.bgcolor = ft.Colors.with_opacity(0.14, color)


class MetricTile(ft.Container):
    """Показатель: подпись, значение, пояснение."""

    def __init__(self, icon, label):
        self._value = ft.Text('—', size=22, weight=ft.FontWeight.W_600, max_lines=1,
                              overflow=ft.TextOverflow.ELLIPSIS)
        self._note = ft.Text(' ', size=11, color=MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        super().__init__(
            ft.Column([
                ft.Row([ft.Icon(icon, size=16, color=MUTED), ft.Text(label, size=12, color=MUTED)], spacing=6),
                self._value,
                self._note,
            ], spacing=4, tight=True),
            padding=14, bgcolor=SURFACE, border_radius=14, border=ft.Border.all(1, BORDER))

    def set(self, value, note=''):
        self._value.value = value
        self._note.value = note or ' '


def number_field(label, value, minimum, maximum, suffix=None, integer=True, **kwargs):
    """Поле для числа; проверяется функцией read_number."""
    field = ft.TextField(label=label, value=f'{value:g}' if not integer else str(value), suffix=suffix,
                         border=input_border(), **kwargs)
    field.data = (minimum, maximum, integer)
    return field


def read_number(field):
    """Число из поля или None; при ошибке показывает её под полем."""
    minimum, maximum, integer = field.data
    try:
        value = float(field.value.strip().replace(',', '.'))
        if integer and value != int(value):
            raise ValueError
        value = int(value) if integer else value
        if not minimum <= value <= maximum:
            raise ValueError
    except (ValueError, OverflowError):
        field.error = f'Число от {minimum:g} до {maximum:g}'
        return None
    field.error = None
    return value


def image_bytes(image):
    """JPEG для показа в интерфейсе."""
    buffer = io.BytesIO()
    image.save(buffer, 'JPEG', quality=88)
    return buffer.getvalue()


def show_message(page, text, error=False):
    page.show_dialog(ft.SnackBar(ft.Text(text, color='#FFFFFF'), bgcolor='#7A2E2A' if error else '#2B3140',
                                 behavior=ft.SnackBarBehavior.FLOATING, duration=3500))
