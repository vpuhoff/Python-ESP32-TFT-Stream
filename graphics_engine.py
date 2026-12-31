# graphics_engine.py
"""Отрисовка экрана метрик: сетка карточек с названием, значением и графиком."""
import math

from PIL import Image, ImageChops, ImageDraw, ImageFont

SUPERSAMPLING = 4  # во сколько раз крупнее рисуются линии и углы, чтобы они были гладкими
FALLBACK_FONTS = ('segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf')
NO_DATA = '—'

# С каких значений число становится жёлтым и красным; можно задать в метрике ключом thresholds
DEFAULT_THRESHOLDS = {'%': (85, 95), '°C': (75, 85)}
RAM_THRESHOLDS = (90, 95)  # процент занятой памяти


def is_number(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def format_number(value):
    """Число не длиннее трёх-четырёх знаков."""
    return f'{value:.1f}' if abs(value) < 9.95 and value != int(value) else f'{value:.0f}'


def split_bytes(value):
    """Байты как число и единица: (54.2, 'GB')."""
    units = ('B', 'KB', 'MB', 'GB', 'TB')
    index = 0
    while value >= 999.5 and index < len(units) - 1:
        value /= 1024
        index += 1
    return value, units[index]


def mix(color, other, amount):
    """Смесь двух цветов: 0 даёт color, 1 даёт other."""
    return tuple(round(a + (b - a) * amount) for a, b in zip(color[:3], other[:3]))


class MonitorGraphicsEngine:
    """Рисует кадр по собранным значениям метрик. Размеры подбираются под ячейку."""

    def __init__(self, resolution, font_path, colors, grid_layout, metric_config,
                 title_font_size, value_font_size, unit_font_size, history_length):
        if not grid_layout or not all(grid_layout):
            raise ValueError("Grid layout must have rows and columns.")
        self.resolution = resolution
        self._font_path = font_path
        self._colors = colors
        self._grid_layout = grid_layout
        self._metric_config = metric_config
        self._history_length = history_length
        # Заданные в настройках размеры служат верхним пределом
        self._max_title_size = title_font_size
        self._max_value_size = value_font_size
        self._max_unit_size = unit_font_size
        self._fonts = {}

    # --- Шрифты ---

    def _font(self, size, bold=False):
        key = (size, bold)
        if key not in self._fonts:
            self._fonts[key] = self._load_font(size, bold)
        return self._fonts[key]

    def _load_font(self, size, bold):
        for path in (self._font_path, *FALLBACK_FONTS):
            try:
                font = ImageFont.truetype(path, size)
            except OSError:
                continue
            try:
                font.set_variation_by_name('SemiBold' if bold else 'Regular')
            except (OSError, ValueError, NotImplementedError):
                pass  # обычный шрифт без вариантов толщины
            return font
        return ImageFont.load_default(size=size)

    def _fit_size(self, text, width, max_size, bold=False, min_size=8):
        """Наибольший размер шрифта, при котором текст помещается в width."""
        size = max(min_size, int(max_size))
        while size > min_size and self._font(size, bold).getlength(text) > width:
            size -= 1
        return size

    # --- Кадр ---

    def draw_frame(self, target_image, data):
        width, height = target_image.size
        target_image.paste(self._colors['background'], (0, 0, width, height))
        rows, columns = len(self._grid_layout), max(len(row) for row in self._grid_layout)
        gap = max(3, round(min(width, height) * 0.02))
        cell_height = (height - gap * (rows + 1)) / rows

        # Названия одного размера во всех карточках
        cell_width = (width - gap * (columns + 1)) / columns
        padding = self._padding(cell_width, cell_height)
        titles = [self._metric_config[key]['title'] for row in self._grid_layout for key in row
                  if key in self._metric_config]
        title_limit = min(self._max_title_size, cell_height * 0.13)
        title_size = min((self._fit_size(title, cell_width - 2 * padding, title_limit) for title in titles),
                         default=10)

        for row_index, row in enumerate(self._grid_layout):
            cell_width = (width - gap * (len(row) + 1)) / len(row)
            for column, key in enumerate(row):
                if key not in self._metric_config:
                    continue
                left = round(gap + column * (cell_width + gap))
                top = round(gap + row_index * (cell_height + gap))
                right = round(gap + column * (cell_width + gap) + cell_width)
                bottom = round(gap + row_index * (cell_height + gap) + cell_height)
                card = self._draw_card(key, (right - left, bottom - top), title_size, data)
                target_image.paste(card, (left, top), self._rounded_mask(card.size, gap * 2))
        return target_image

    @staticmethod
    def _padding(width, height):
        return max(4, round(min(width, height) * 0.08))

    @staticmethod
    def _rounded_mask(size, radius):
        scale = SUPERSAMPLING
        mask = Image.new('L', (size[0] * scale, size[1] * scale), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * scale, fill=255)
        return mask.resize(size, Image.Resampling.LANCZOS)

    def _draw_card(self, key, size, title_size, data):
        config = self._metric_config[key]
        width, height = size
        padding = self._padding(width, height)
        surface = self._colors.get('card', mix(self._colors['background'], (255, 255, 255), 0.07))
        card = Image.new('RGB', size, surface)

        # Графики под текстом: он всегда остаётся читаемым
        graph_top = round(height * 0.62)
        for history, color, value_range in self._graphs(key, config, data):
            self._draw_graph(card, history, color, value_range, (0, graph_top, width, height))

        draw = ImageDraw.Draw(card)
        draw.text((padding, padding + round(title_size * 0.72)), config['title'], font=self._font(title_size),
                  fill=self._colors['foreground'], anchor='ls')
        text_top = padding + title_size + round(height * 0.05)
        text_box = (padding, text_top, width - padding, graph_top)

        if key == 'disk_usage':
            self._draw_speeds(draw, config, data, text_box)
        else:
            value, unit, color = self._value(key, config, data)
            self._draw_value(draw, value, unit, color, text_box)
        return card

    # --- Значения ---

    def _value(self, key, config, data):
        """Текст значения, единица и цвет значения."""
        normal = self._colors['value_color']
        if key == 'ram_usage':
            used, total = self._current(data, 'ram_used'), self._current(data, 'ram_total')
            if used is None or not total:
                return NO_DATA, '', self._colors['error']
            total_number, unit = split_bytes(total)
            used_number = used * total_number / total  # в тех же единицах, что и общий объём
            color = self._level_color(used / total * 100, config.get('thresholds', RAM_THRESHOLDS))
            return format_number(used_number), f'/{format_number(total_number)} {unit}', color or normal

        value = self._current(data, key)
        if value is None:
            return NO_DATA, '', self._colors['error']
        unit = config.get('unit', '').strip()
        color = self._level_color(value, config.get('thresholds', DEFAULT_THRESHOLDS.get(unit)))
        return format_number(value) if unit not in DEFAULT_THRESHOLDS else f'{value:.0f}', unit, color or normal

    def _level_color(self, value, thresholds):
        if not thresholds:
            return None
        warning, critical = thresholds
        if value >= critical:
            return self._colors.get('critical', (255, 95, 86))
        if value >= warning:
            return self._colors.get('warning', (255, 189, 46))
        return None

    @staticmethod
    def _current(data, key):
        value = data.get(key, {}).get('current')
        return value if is_number(value) else None

    def _draw_value(self, draw, value, unit, color, box):
        left, top, right, bottom = box
        limit = min(self._max_value_size, (bottom - top) * 0.92)
        size = int(limit)
        while True:
            unit_font = self._font(max(9, min(int(self._max_unit_size), round(size * 0.45))))
            font = self._font(size, bold=True)
            unit_gap = max(2, size // 10) if unit else 0
            if size <= 9 or font.getlength(value) + unit_gap + unit_font.getlength(unit) <= right - left:
                break
            size -= 1
        # Высота цифр примерно 0.7 от размера шрифта: ставим их по центру области
        baseline = round((top + bottom) / 2 + size * 0.35)
        draw.text((left, baseline), value, font=font, fill=color, anchor='ls')
        draw.text((left + font.getlength(value) + unit_gap, baseline), unit, font=unit_font,
                  fill=self._colors['foreground'], anchor='ls')

    def _draw_speeds(self, draw, config, data, box):
        """Две строки: чтение и запись."""
        left, top, right, bottom = box
        rows = (('R', 'disk_read', self._color(config, 'color_read')),
                ('W', 'disk_write', self._color(config, 'color_write')))
        row_height = (bottom - top) / len(rows)
        size = int(min(self._max_value_size, row_height * 0.85))
        # Самая широкая возможная строка: размер не должен прыгать вместе со значениями
        while size > 7 and self._speed_width(size, '888', 'MB/s') > right - left:
            size -= 1
        for index, (label, key, color) in enumerate(rows):
            baseline = round(top + row_height * (index + 0.5) + size * 0.35)
            label_font, font, unit_font = self._speed_fonts(size)
            draw.text((left, baseline), label, font=label_font, fill=color, anchor='ls')
            x = left + label_font.getlength('W') + size * 0.35
            value = self._current(data, key)
            if value is None:
                draw.text((x, baseline), NO_DATA, font=font, fill=self._colors['error'], anchor='ls')
                continue
            number, unit = split_bytes(value)
            text = format_number(number)
            draw.text((x, baseline), text, font=font, fill=self._colors['value_color'], anchor='ls')
            draw.text((x + font.getlength(text) + size * 0.15, baseline), f'{unit}/s', font=unit_font,
                      fill=self._colors['foreground'], anchor='ls')

    def _speed_fonts(self, size):
        small = max(7, round(size * 0.6))
        return self._font(max(7, round(size * 0.75)), bold=True), self._font(size, bold=True), self._font(small)

    def _speed_width(self, size, value, unit):
        label_font, font, unit_font = self._speed_fonts(size)
        return (label_font.getlength('W') + size * 0.5 + font.getlength(value) + unit_font.getlength(unit))

    # --- Графики ---

    def _color(self, config, name):
        return tuple(config.get(name, self._colors['graph_line']))[:3]

    def _graphs(self, key, config, data):
        """Список (история, цвет, диапазон) для карточки."""
        def history(name):
            return list(data.get(name, {}).get('history', ()))

        if key == 'disk_usage':
            speeds = (('disk_read', 'color_read'), ('disk_write', 'color_write'))
            peak = max((value for name, _ in speeds for value in history(name) if is_number(value)), default=0)
            value_range = (0, max(peak * 1.15, 1024 * 1024))
            return [(history(name), self._color(config, color), value_range) for name, color in speeds]
        if key == 'ram_usage':
            return [(history('ram_used'), self._color(config, 'color'),
                     (0, self._current(data, 'ram_total') or 1))]

        values = history(key)
        value_range = config.get('range')
        if not value_range:
            peak = max((value for value in values if is_number(value)), default=0)
            value_range = (0, max(peak * 1.15, 1))
        return [(values, self._color(config, 'color'), value_range)]

    def _draw_graph(self, image, history, color, value_range, box):
        """Линия с полупрозрачной заливкой; пропуски в данных остаются пропусками."""
        left, top, right, bottom = box
        width, height = right - left, bottom - top
        low, high = value_range
        span = (high - low) or 1
        scale = SUPERSAMPLING
        line_width = 1.6 * scale
        margin = line_width / 2 + 1

        # Свежее значение всегда справа, даже если история ещё не набралась
        offset = self._history_length - len(history)
        segments, segment = [], []
        for index, value in enumerate(history):
            if not is_number(value):
                if segment:
                    segments.append(segment)
                segment = []
                continue
            level = min(1.0, max(0.0, (value - low) / span))
            x = (offset + index) / max(1, self._history_length - 1) * width * scale
            segment.append((x, height * scale - margin - level * (height * scale - 2 * margin)))
        if segment:
            segments.append(segment)
        if not segments:
            return

        size = (width * scale, height * scale)
        fill, line = Image.new('L', size, 0), Image.new('L', size, 0)
        fill_draw, line_draw = ImageDraw.Draw(fill), ImageDraw.Draw(line)
        for points in segments:
            if len(points) == 1:
                x, y = points[0]
                points = [(x - scale, y), (x, y)]
            fill_draw.polygon([(points[0][0], size[1]), *points, (points[-1][0], size[1])], fill=255)
            line_draw.line(points, fill=255, width=round(line_width), joint='curve')

        # Заливка плавно гаснет книзу
        fade = Image.linear_gradient('L').transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((width, height))
        fade = fade.point(lambda level: 26 + level * 84 // 255)
        fill = ImageChops.multiply(fill.resize((width, height), Image.Resampling.BOX), fade)
        image.paste(color, (left, top), fill)
        image.paste(color, (left, top), line.resize((width, height), Image.Resampling.BOX))
