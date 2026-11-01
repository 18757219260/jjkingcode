"""Strict, versioned declarations for optional user-input interactions."""
from __future__ import annotations

from datetime import date
import json
import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

MAX_SCHEMA_BYTES = 64 * 1024
MAX_VALUE_BYTES = 32 * 1024
INTERACTION_TTL = 24 * 3600
Name = Annotated[str, Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,63}$')]
Hash = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
InteractionStatus = Literal['pending', 'submitted', 'cancelled', 'expired', 'superseded']


class InteractionModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True,
                              json_schema_serialization_defaults_required=True)

    @model_validator(mode='before')
    @classmethod
    def strict_version(cls, value):
        if isinstance(value, dict) and 'version' in value and type(value['version']) is not int:
            raise ValueError('version须为整数，不能使用布尔值或字符串')
        return value


class InputOption(InteractionModel):
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=200)


class InputField(InteractionModel):
    name: Name
    label: str = Field(min_length=1, max_length=200)
    type: Literal['text', 'textarea', 'number', 'date', 'select', 'radio', 'checkbox']
    required: bool = False
    default: JsonValue = None
    options: list[InputOption] = Field(default_factory=list, max_length=200)
    allow_custom: bool = False
    minimum: int | float | None = None
    maximum: int | float | None = None
    integer: bool = False
    min_length: int | None = Field(default=None, ge=0, le=8192)
    max_length: int | None = Field(default=None, ge=1, le=8192)

    @model_validator(mode='after')
    def consistent(self):
        if self.type in {'select', 'radio'}:
            if not self.options or len({option.value for option in self.options}) != len(self.options):
                raise ValueError('选择字段须有不重复的选项值')
        elif self.options or self.allow_custom:
            raise ValueError('只有选择字段可定义选项或自由文本')
        if self.type != 'number' and (self.minimum is not None or self.maximum is not None or self.integer):
            raise ValueError('数值约束只能用于number')
        if any(value is not None and not math.isfinite(value) for value in (self.minimum, self.maximum)):
            raise ValueError('数值范围必须有限')
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError('数值范围顺序错误')
        if self.type not in {'text', 'textarea'} and (self.min_length is not None or self.max_length is not None):
            raise ValueError('长度约束只能用于文本')
        if self.min_length is not None and self.max_length is not None and self.min_length > self.max_length:
            raise ValueError('文本长度范围顺序错误')
        if self.default is not None:
            validate_field(self, self.default)
        return self


class DateRangeRule(InteractionModel):
    type: Literal['date_range']
    start: Name
    end: Name
    max_days: int | None = Field(default=None, ge=0, le=36600)


class InteractionForm(InteractionModel):
    version: Literal[1] = 1
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=2000)
    schema_id: str | None = Field(default=None, max_length=160, pattern=r'^[A-Za-z0-9_.-]+$')
    fields: list[InputField] = Field(min_length=1, max_length=32)
    rules: list[DateRangeRule] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def consistent(self):
        fields = {item.name: item for item in self.fields}
        if len(fields) != len(self.fields):
            raise ValueError('字段名不得重复')
        if sum(len(item.options) for item in self.fields) > 200:
            raise ValueError('选项总数超过200')
        for rule in self.rules:
            if rule.start == rule.end or any(name not in fields or fields[name].type != 'date' for name in (rule.start, rule.end)):
                raise ValueError('日期规则必须引用两个不同的date字段')
        if len(json.dumps(self.model_dump(exclude_none=True), ensure_ascii=False, allow_nan=False).encode()) > MAX_SCHEMA_BYTES:
            raise ValueError('交互声明超过64KiB')
        return self


class QuestionOption(InteractionModel):
    label: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=500)


class QuestionRequest(InteractionModel):
    question: str = Field(min_length=1, max_length=2000)
    options: list[QuestionOption] | None = Field(default=None, max_length=200)
    allow_freetext: bool = True
    form: InteractionForm | None = None
    form_file: str | None = Field(default=None, min_length=1, max_length=1024)

    @model_validator(mode='after')
    def one_declaration(self):
        if sum(bool(item) for item in (self.options, self.form, self.form_file)) > 1:
            raise ValueError('options、form、form_file只能选择一种')
        return self

    def inline_form(self) -> InteractionForm:
        if self.form is not None:
            return self.form
        if self.form_file is not None:
            raise ValueError('文件声明须通过当前任务安全读取')
        field = {'name': 'answer', 'label': self.question[:200], 'required': True}
        if self.options:
            field.update(type='radio', options=[{'label': item.label, 'value': item.label} for item in self.options],
                         allow_custom=self.allow_freetext)
        else:
            field.update(type='text', max_length=4096)
        return InteractionForm.model_validate({'version': 1, 'title': self.question[:200], 'fields': [field]})


class InteractionResponse(InteractionModel):
    action: Literal['submit', 'cancel']
    version: Literal[1]
    schema_sha256: Hash
    request_key: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    values: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode='after')
    def bounded(self):
        if self.action == 'cancel' and self.values:
            raise ValueError('取消交互不能提交字段值')
        if len(json.dumps(self.values, ensure_ascii=False, allow_nan=False).encode()) > MAX_VALUE_BYTES:
            raise ValueError('提交值超过32KiB')
        return self


class InteractionView(InteractionModel):
    interaction_id: str
    session_id: str
    origin_run_id: str
    status: InteractionStatus
    question: str
    title: str
    version: Literal[1] = 1
    schema_sha256: Hash
    source_sha256: Hash | None = None
    skill_name: str | None = None
    created_at: float
    expires_at: float
    form: InteractionForm | None = None
    values: dict[str, JsonValue] | None = None
    response_run_id: str | None = None
    response_request_key: str | None = None


def validate_field(field: InputField, value):
    def invalid(reason):
        raise ValueError(f'{field.label}：{reason}')

    if field.type == 'checkbox':
        if type(value) is not bool:
            invalid('须为布尔值')
    elif field.type == 'number':
        if type(value) not in (int, float) or not math.isfinite(value):
            invalid('须为有限数值')
        if field.integer and type(value) is not int:
            invalid('须为整数')
        if field.minimum is not None and value < field.minimum or field.maximum is not None and value > field.maximum:
            invalid('超出数值范围')
    else:
        if not isinstance(value, str) or '\0' in value:
            invalid('须为文本')
        if field.required and not value.strip():
            invalid('不能为空')
        if field.type == 'date':
            try:
                if date.fromisoformat(value).isoformat() != value:
                    invalid('须为YYYY-MM-DD日期')
            except ValueError:
                invalid('须为合法YYYY-MM-DD日期')
        elif field.type in {'select', 'radio'}:
            if value not in {item.value for item in field.options} and not field.allow_custom:
                invalid('不在选项中')
            if len(value) > 4096:
                invalid('文本过长')
        elif len(value) < (field.min_length or 0) or len(value) > (field.max_length or (8192 if field.type == 'textarea' else 4096)):
            invalid('超出文本长度范围')
    return value


def validate_values(form: InteractionForm, values: dict) -> dict:
    if not isinstance(values, dict) or set(values) - {item.name for item in form.fields}:
        raise ValueError('提交含未知字段或不是对象')
    if len(json.dumps(values, ensure_ascii=False, allow_nan=False).encode()) > MAX_VALUE_BYTES:
        raise ValueError('提交值超过32KiB')
    result = {}
    for field in form.fields:
        if field.name in values:
            result[field.name] = validate_field(field, values[field.name])
        elif field.default is not None:
            result[field.name] = field.default
        elif field.required:
            raise ValueError(f'{field.label}：必填项未提供')
    for rule in form.rules:
        if rule.start in result and rule.end in result:
            start, end = date.fromisoformat(result[rule.start]), date.fromisoformat(result[rule.end])
            if start > end or rule.max_days is not None and (end - start).days > rule.max_days:
                raise ValueError('日期顺序或跨度不符合声明')
    return result
