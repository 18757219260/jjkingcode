"""档案合并与原子保存。只去除内容完全相同的事件，不猜测事件身份。"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import tempfile

_EXTENSION_FLAGS = {
    'soil_and_nutrients': 'enable_soil',
    'cost_and_economics': 'enable_costs',
    'gis_info': 'enable_gis',
    'weather_ref': 'enable_weather',
}


def load_config(config_path=None):
    defaults = {flag: False for flag in [*_EXTENSION_FLAGS.values(), 'enable_variety']}
    path = Path(config_path) if config_path is not None else Path(__file__).with_name('config.json')
    if not path.exists() and config_path is None:
        return defaults
    with path.open(encoding='utf-8') as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or not isinstance(data.get('modules', data), dict):
        raise ValueError('配置必须是对象，modules 必须是开关对象。')
    modules = data.get('modules', data)
    for key in defaults:
        if key in modules:
            if not isinstance(modules[key], bool):
                raise ValueError(f'{key} 必须是 JSON 布尔值 true/false。')
            defaults[key] = modules[key]
    return defaults


def sanitize_filename(name):
    text = str(name or '').strip()
    text = re.sub(r'[\r\n\t]', '', text).replace('..', '_')
    text = re.sub(r'[\\/*?:"<>|]', '_', text)
    text = re.sub(r'\s+', '_', text).strip('._ ')[:64] or 'default_zone'
    if re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]', text.split('.')[0], re.IGNORECASE):
        text = '_' + text
    return text


def _merge(old, new):
    if isinstance(old, dict) and isinstance(new, dict):
        merged = dict(old)
        for key, value in new.items():
            if value is not None:
                merged[key] = _merge(old[key], value) if key in old else value
        return merged
    if isinstance(old, list) and isinstance(new, list):
        merged = list(old)
        for value in new:
            if value not in merged:
                merged.append(value)
        return merged
    return new


def _atomic_write(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix=f'.{path.name}.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def merge_and_save_record(new_data, output_dir='skill_outputs', config_path=None):
    # schema 保留兼容入口，因此在调用时再解析模型依赖。
    if __package__:
        from .schema import AgriculturalRecord, soft_validate
    else:
        from schema import AgriculturalRecord, soft_validate

    config = load_config(config_path)
    if isinstance(new_data, AgriculturalRecord):
        new_data = new_data.model_dump()
    record = AgriculturalRecord.model_validate(new_data)
    data = record.model_dump(mode='json')
    zone = record.basic_info.management_zone or record.basic_info.field_location
    year = record.basic_info.crop_year or dt.date.today().year
    path = Path(output_dir) / f'{sanitize_filename(zone)}_{year}.json'

    for key, flag in _EXTENSION_FLAGS.items():
        if not config[flag]:
            data.pop(key, None)

    if path.exists():
        try:
            with path.open(encoding='utf-8') as stream:
                previous = json.load(stream)
            old = AgriculturalRecord.model_validate(previous)
        except (ValueError, TypeError) as exc:
            raise ValueError(f'旧档案无法校验，已保留原文件，须先人工恢复：{path}') from exc
        old_crop, new_crop = old.basic_info.crop_type, record.basic_info.crop_type
        if old_crop and new_crop and old_crop != new_crop:
            raise ValueError('同名档案作物不同，拒绝混合；请为不同作季使用独立管理分区。')
        old_data = old.model_dump(mode='json')
        # 未启用的扩展不能接收新值，也不能因此删除已有档案的值。
        for key in _EXTENSION_FLAGS:
            if key not in previous:
                old_data.pop(key, None)
        data = _merge(old_data, data)
        data['id'] = old.id
        data['created_at'] = old.created_at

    data['updated_at'] = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    validated = AgriculturalRecord.model_validate(data)
    warnings = list(validated.validation_warnings)
    for warning in soft_validate(validated):
        if warning not in warnings:
            warnings.append(warning)
    validated.validation_warnings = warnings
    result = validated.model_dump(mode='json')
    for key, flag in _EXTENSION_FLAGS.items():
        if not config[flag] and key not in data:
            result.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, result)
    return {'status': 'success', 'file_path': str(path), 'record': result, 'warnings': warnings}
