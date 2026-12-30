# config_store.py
"""
Изменение отдельных значений в config.yaml.

Файл правится точечно: меняются только нужные строки, а комментарии,
порядок и форматирование остальных остаются как были.
"""
import json
import os

import yaml


def _to_yaml(value):
    """Значение в однострочной записи YAML."""
    if isinstance(value, dict):
        return '{' + ', '.join(f'{key}: {_to_yaml(item)}' for key, item in value.items()) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(_to_yaml(item) for item in value) + ']'
    return json.dumps(value, ensure_ascii=False)  # строки, числа, true/false/null


def _last_leaf(node):
    """Последний вложенный узел: у блочных коллекций end_mark захватывает лишние строки."""
    while isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        node = last[1] if isinstance(last, tuple) else last
    return node


class ConfigStore:
    def __init__(self, path):
        self.path = os.path.abspath(path)

    def set_pipeline_values(self, index, values):
        self._set_values(('pipelines', index), values)

    def set_global_values(self, values):
        self._set_values(('global_settings',), values)

    def _set_values(self, path, values):
        with open(self.path, encoding='utf-8', newline='') as file:
            text = file.read()

        mapping = yaml.compose(text, Loader=yaml.SafeLoader)
        expected = yaml.safe_load(text)
        target = expected
        for step in path:
            if isinstance(step, int):
                mapping = mapping.value[step]
            else:
                mapping = next((value for key, value in mapping.value if key.value == step), None)
            if mapping is None:
                raise ValueError(f"В {self.path} нет раздела {step}")
            target = target[step]
        if not isinstance(mapping, yaml.MappingNode) or mapping.flow_style or not mapping.value:
            raise ValueError(f"Раздел {path} в {self.path} нельзя изменить автоматически")

        newline = '\r\n' if '\r\n' in text else '\n'
        existing = {key.value: (key, value) for key, value in mapping.value}
        edits = []  # (начало, конец, новый текст)
        new_lines = ''
        for name, value in values.items():
            if name in existing:
                node = existing[name][1]
                start, end = node.start_mark.index, _last_leaf(node).end_mark.index
                prefix = '' if start and text[start - 1].isspace() else ' '
                edits.append((start, end, prefix + _to_yaml(value)))
            else:
                indent = ' ' * mapping.value[0][0].start_mark.column
                new_lines += f'{newline}{indent}{name}: {_to_yaml(value)}'
            target[name] = list(value) if isinstance(value, tuple) else value
        if new_lines:
            # Новые ключи ставим после источника изображения, а если его нет, после первого ключа
            anchor = existing.get('image_source_mode', mapping.value[0])[1]
            line_end = text.find('\n', _last_leaf(anchor).end_mark.index)
            line_end = len(text) if line_end < 0 else line_end - (newline == '\r\n')
            edits.append((line_end, line_end, new_lines))

        for start, end, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[end:]
        if yaml.safe_load(text) != expected:
            raise ValueError(f"Не удалось безопасно изменить {self.path}, файл не тронут")

        temporary = self.path + '.tmp'
        with open(temporary, 'w', encoding='utf-8', newline='') as file:
            file.write(text)
        os.replace(temporary, self.path)
