"""Review a workbook produced by one approved, replayable command step."""
from __future__ import annotations

from collections import defaultdict
import math
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from jjkingcode.common.media import MediaError
from jjkingcode.tools import documents
from . import db
from .protocol import PublicModel
from .run_requests import content_hash, digest, relative_path, request_key


class CellAddress(PublicModel):
    sheet: str = Field(min_length=1, max_length=31)
    cell: str = Field(pattern=r'^[A-Z]{1,2}[1-9][0-9]{0,4}$')


class SourceCell(CellAddress):
    path: str = Field(min_length=1, max_length=1024)

    @field_validator('path')
    @classmethod
    def workbook_path(cls, value):
        return _xlsx_path(value)


class OutputCell(CellAddress):
    sources: list[SourceCell] = Field(min_length=1, max_length=8)


class ReviewRecipe(PublicModel):
    version: Literal[1] = 1
    output: str = Field(min_length=1, max_length=1024)
    cells: list[OutputCell] = Field(min_length=1, max_length=documents.MAX_REVIEW_CELLS)

    @field_validator('output')
    @classmethod
    def workbook_path(cls, value):
        return _xlsx_path(value)

    @model_validator(mode='after')
    def distinct_cells(self):
        anchors = {(entry.sheet, entry.cell) for entry in self.cells}
        if len(anchors) != len(self.cells):
            raise ValueError('结果单元格不得重复声明')
        for entry in self.cells:
            if len({(item.path, item.sheet, item.cell) for item in entry.sources}) != len(entry.sources):
                raise ValueError('同一结果的来源单元格不得重复')
        return self


class Correction(PublicModel):
    artifact_sha256: str
    output: CellAddress
    source: SourceCell
    source_sha256: str
    value: str | bool | int | float | None
    reason: str = Field(default='', max_length=300)
    request_key: str

    @field_validator('value')
    @classmethod
    def literal(cls, value):
        if isinstance(value, str) and (len(value) > documents.MAX_CELL_LITERAL or any(ord(char) < 32 and char not in '\t\r\n' for char in value)):
            raise ValueError(f'文本须在{documents.MAX_CELL_LITERAL}字符以内，且不含控制字符')
        if type(value) in {int, float} and (abs(value) > 10 ** 15 or not math.isfinite(value)):
            raise ValueError('数字须有限且绝对值不超过10^15')
        return value

    @model_validator(mode='after')
    def versions(self):
        content_hash(self.artifact_sha256)
        content_hash(self.source_sha256)
        request_key(self.request_key)
        return self


def _xlsx_path(value):
    if PurePosixPath(value).suffix.lower() != '.xlsx':
        raise ValueError('只支持XLSX路径')
    return relative_path(value)


def _parse(model, value):
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise MediaError('审阅声明或纠错参数无效', code='invalid_workbook_review', status=400) from exc


class WorkbookReview:
    def __init__(self, workspace):
        self.workspace = workspace

    @staticmethod
    def _manifest(spec):
        return {item['path']: item for item in spec['manifest'] if item['kind'] == 'file'}

    def _input(self, uid, spec, path):
        item = self._manifest(spec).get(path)
        if item is None:
            raise MediaError('声明的来源未包含在执行快照内', code='review_input_missing', status=409)
        return item, self.workspace.read_frozen_file(uid, spec['snapshot_run_id'], item)

    def prepare(self, uid, spec):
        """Freeze and validate the recipe before presenting the command approval."""
        import json

        if not documents.available('.xlsx'):
            raise MediaError('本地XLSX审阅依赖未安装', code='document_not_ready', status=503)
        _, data = self._input(uid, spec, spec['review_file'])
        if not 0 < len(data) <= 64 * 1024:
            raise MediaError('审阅声明须为64 KiB以内的JSON', code='invalid_workbook_review', status=400)
        try:
            recipe = _parse(ReviewRecipe, json.loads(data))
        except (ValueError, UnicodeError) as exc:
            raise MediaError('审阅声明不是有效JSON', code='invalid_workbook_review', status=400) from exc
        if any(item['path'] == recipe.output or item['path'].startswith(recipe.output + '/') for item in spec['manifest']):
            raise MediaError('审阅成果必须是脚本新生成的文件，不能是冻结输入', code='review_output_conflict', status=409)
        paths = {source.path for cell in recipe.cells for source in cell.sources}
        if len(paths) > 8:
            raise MediaError('一次最多引用8份工作簿', code='invalid_workbook_review', status=400)
        inputs = self._manifest(spec)
        for path in paths:
            item = inputs.get(path)
            if item is None or not 0 < item['size_bytes'] <= documents.MAX_DOCUMENT_BYTES:
                raise MediaError('请冻结所有声明来源，每份XLSX须在8 MiB以内', code='review_input_missing', status=409)
        return recipe.model_dump(mode='json')

    def _open(self, uid, aid):
        artifact = self.workspace.artifact(uid, aid)
        review = artifact['metadata'].get('workbook_review')
        spec = db.repo.get_run_request(uid, artifact['run_id']) or {}
        if not isinstance(review, dict) or review.get('version') != 1 or not spec.get('review_recipe') \
                or review.get('recipe_sha256') != digest(spec['review_recipe']):
            raise MediaError('此成果没有已冻结的审阅声明', code='review_unavailable', status=404)
        return artifact, spec, _parse(ReviewRecipe, spec['review_recipe'])

    @staticmethod
    def _output(recipe, address):
        match = next((item for item in recipe.cells if (item.sheet, item.cell) == (address.sheet, address.cell)), None)
        if match is None:
            raise MediaError('此结果单元格没有声明来源', code='review_invalid_cell', status=404)
        return match

    def read(self, uid, aid, sheet, cell=None):
        artifact, spec, recipe = self._open(uid, aid)
        if cell is None:
            return {'cells': [entry.cell for entry in recipe.cells if entry.sheet == sheet]}
        address = _parse(CellAddress, {'sheet': sheet, 'cell': cell})
        output = self._output(recipe, address)
        groups = defaultdict(list)
        for item in output.sources:
            groups[item.path].append({'sheet': item.sheet, 'cell': item.cell})
        sources = []
        for path, addresses in groups.items():
            item, data = self._input(uid, spec, path)
            for value in documents.workbook_review(data, addresses)['cells']:
                sources.append({**value, 'path': path, 'sha256': item['sha256']})
        return {'artifact_sha256': artifact['sha256'], 'output': address.model_dump(), 'sources': sources}

    def revision(self, uid, sid, aid, body):
        correction = _parse(Correction, body)
        artifact, spec, recipe = self._open(uid, aid)
        if artifact['session_id'] != sid or self.workspace.owned_run(uid, artifact['run_id'])['status'] != 'completed':
            raise MediaError('只能纠错已完成的本会话成果', code='review_unavailable', status=409)
        if correction.artifact_sha256 != artifact['sha256']:
            raise MediaError('成果版本已变化，请重新打开', code='input_version_conflict', status=409)
        match = self._output(recipe, correction.output)
        if correction.source not in match.sources:
            raise MediaError('所选单元格不属于此结果的声明来源', code='review_invalid_cell', status=409)
        item = self._manifest(spec).get(correction.source.path)
        if item is None or item['sha256'] != correction.source_sha256:
            raise MediaError('来源版本与冻结输入不一致', code='input_version_conflict', status=409)
        info = {'parent_artifact_id': aid, **correction.model_dump(mode='json', exclude={'request_key'})}
        return artifact['run_id'], correction.request_key, {**spec, 'review_revision': info}

    @staticmethod
    def replace_value(snapshot, revision):
        address = {key: revision['source'][key] for key in ('sheet', 'cell')}
        result = documents.workbook_review(snapshot, [address], change={'value': revision['value']})
        old = result['cells'][0]['value']
        if type(old) is type(revision['value']) and old == revision['value']:
            raise MediaError('纠错值未变化，无需重新运行', code='review_no_change', status=409)
        return result['data'], old

    def output_metadata(self, uid, spec, data):
        recipe = _parse(ReviewRecipe, spec['review_recipe'])
        addresses = [{'sheet': entry.sheet, 'cell': entry.cell} for entry in recipe.cells]
        current = documents.workbook_review(data, addresses)['cells']
        value = {'version': 1, 'recipe_sha256': digest(spec['review_recipe'])}
        revision = spec.get('review_revision')
        if revision is not None:
            prior = self.workspace.artifact(uid, revision['parent_artifact_id'], read=True)
            if prior['sha256'] != revision['artifact_sha256']:
                raise MediaError('原成果版本不可用', code='input_version_conflict', status=409)
            previous = documents.workbook_review(prior['data'], addresses)['cells']
            source = _parse(SourceCell, revision['source'])
            warnings = []
            changes = []
            for rule, before, after in zip(recipe.cells, previous, current, strict=True):
                old, new = before['value'], after['value']
                if old == new and type(old) is type(new):
                    continue
                change = {'sheet': rule.sheet, 'cell': rule.cell, 'old': old, 'new': new}
                (changes if source in rule.sources else warnings).append(change)
            value.update(parent_artifact_id=prior['id'], source=revision['source'], reason=revision['reason'],
                         old=revision['old_value'], new=revision['value'], changes=changes, unexpected=warnings)
        return value
