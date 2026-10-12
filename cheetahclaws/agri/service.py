"""Agricultural workflow orchestration over strict models and local SQLite."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import mimetypes
import math
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

from .extractor import AgriExtractor
from .media import MediaManager
from . import cloud_media, documents
from .models import (AgriError, AgriculturalRecord, ExtendedRecord, SourceReference,
                     convert_measurement, soft_warnings, validate_record)
from .store import SQLiteStore


MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_DRAFT_ATTACHMENTS = 5
MAX_PARSE_CHARS = 32 * 1024
MAX_QUESTIONS_PER_TURN = 5
_ALLOWED_MIME = {
    "text/plain": {".txt", ".log"},
    "text/csv": {".csv"},
    "application/json": {".json"},
    "application/pdf": {".pdf"},
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {".xlsx"},
    "image/png": {".png"}, "image/jpeg": {".jpg", ".jpeg"},
    "video/mp4": {".mp4"},
    "audio/wav": {".wav"}, "audio/x-wav": {".wav"},
    "audio/mpeg": {".mp3"}, "audio/mp4": {".m4a", ".mp4"}, "audio/x-m4a": {".m4a"},
    "audio/webm": {".webm"}, "audio/ogg": {".ogg"}, "audio/opus": {".ogg"},
}
_EVENT_FIELDS = {
    "fertilization": {"category", "id", "date", "raw", "period", "fertilizer_type", "product_name",
                      "npk_ratio", "n", "p2o5", "k2o", "product_amount_raw", "amount_raw",
                      "amount_basis", "amount_kg_per_mu", "application_method", "method",
                      "growth_stage", "notes"},
    "irrigation": {"category", "id", "date", "raw", "operation_type", "water_depth", "drainage_depth",
                   "amount_mm", "amount_raw", "amount_basis", "method", "growth_stage"},
    "protection": {"category", "id", "date", "raw", "target", "pesticide_name", "dosage", "amount_raw",
                   "amount_basis", "dosage_kg_per_mu", "application_method", "method", "growth_stage",
                   "water_volume_L_per_mu", "notes"},
    "observation": {"category", "id", "date", "raw", "growth_stage_or_leaf_age", "observation_notes"},
}
_ONCE_EVENT_FIELDS = {
    "fertilization": {"id", "date", "period", "fertilizer_type", "amount_kg_per_mu",
                      "application_method", "growth_stage", "notes"},
    "irrigation": {"operation_type", "date", "water_depth", "drainage_depth", "amount_mm",
                   "method", "growth_stage"},
    "protection": {"id", "date", "target", "pesticide_name", "dosage", "dosage_kg_per_mu",
                   "application_method", "growth_stage", "water_volume_L_per_mu", "notes"},
    "observation": {"date", "growth_stage_or_leaf_age", "observation_notes"},
}


class DraftResponse(dict):
    @property
    def id(self): return self["id"]
    @property
    def version(self): return self["revision"]
    @property
    def revision(self): return self["revision"]
    @property
    def possible_duplicates(self): return self.get("possible_duplicates", [])


class RecordResponse(dict):
    @property
    def id(self): return self["id"]


class AgriService:
    """Small public interface for drafts, confirmation, records, and media."""

    def __init__(self, base_dir: str | os.PathLike[str] | None = None):
        self.store = SQLiteStore(base_dir)
        self.media = MediaManager(self.store.attachments_dir, MAX_ATTACHMENT_BYTES)
        self.extractor = AgriExtractor()

    @staticmethod
    def schema() -> dict[str, Any]:
        record_schema = AgriculturalRecord.model_json_schema() if AgriculturalRecord is not None else {}
        extension_schema = ExtendedRecord.model_json_schema()
        return {
            "json_schema": {"record": record_schema, "extensions": extension_schema,
                            "field_states": ["unknown", "unrecorded", "not_implemented"]},
            "labels": {
                "contact.name": "农户姓名", "contact.phone": "联系电话", "contact.location": "田块位置",
                "contact.longitude": "经度", "contact.latitude": "纬度", "basic_info.crop_type": "作物类型",
                "basic_info.area_mu": "种植面积", "basic_info.variety_name": "品种",
                "sowing_info.sowing_date": "播种日期", "sowing_info.seed_rate_kg_per_mu": "播种量",
                "sowing_info.base_seedlings_wan_per_mu": "基本苗", "fertilizer_nutrients": "肥料 N-P₂O₅-K₂O",
                "fertilization_records": "底肥与追肥", "irrigation_records": "灌溉记录",
                "harvest_info.harvest_date": "收获日期", "harvest_info.yield_kg_per_mu": "亩产",
                "harvest_info.moisture_content_pct": "收获含水量", "cost_and_economics": "成本与收益",
                "scouting_and_phenology": "生育期", "sowing_technology": "耕作与播种技术",
                "drip_tape": "滴灌带铺设时机", "sales_price": "粮食销售价格",
            },
            "units": {
                "area_mu": "亩", "sowing_info.seed_rate_kg_per_mu": "kg/亩",
                "fertilization_records.amount_kg_per_mu": "kg/亩",
                "fertilizer_nutrients.product_amount_kg_per_mu": "kg/亩",
                "fertilizer_nutrients.nutrient_amount_kg_per_mu": "kg/亩养分",
                "irrigation_records.amount_mm": "mm", "harvest_info.yield_kg_per_mu": "kg/亩",
                "harvest_info.moisture_content_pct": "%", "cost_and_economics": "元/亩",
                "sales_price": "原始价格单位：元/亩、元/斤或元/kg；不混作亩收入",
            },
        }

    @staticmethod
    def capabilities(config: dict[str, Any] | None = None) -> dict[str, Any]:
        cloud = cloud_media.readiness(config)
        pdf = documents.available(".pdf")
        xlsx = documents.available(".xlsx")
        return {"capabilities": [
            {"id": "structured_record", "name": "农事结构化记录", "status": "ready", "description": "建立、校验、确认并查询农事记录", "available": True},
            {"id": "text_extraction", "name": "自然语言提取", "status": "ready", "description": "使用当前会话模型；无模型时可用结构化 JSON 保存", "available": True},
            {"id": "attachment_text", "name": "文本附件提取", "status": "ready", "description": "读取 TXT、CSV、JSON 附件", "available": True},
            {"id": "pdf_xlsx", "name": "本地PDF/XLSX提取", "status": "ready" if pdf and xlsx else "not_ready",
             "description": "在本地读取文字PDF和工作表，不上传云端；扫描PDF仍需人工整理或OCR", "available": pdf and xlsx,
             "pdf_available": pdf, "xlsx_available": xlsx},
            {"id": "image_ocr", "name": "云端图片理解", "status": "ready" if cloud["vision"] else "not_ready",
             "description": "智谱GLM-4V-Flash；需明确同意外发，识别后人工校对；已配置不代表已验证连接", "available": cloud["vision"], "connection": "unverified"},
            {"id": "asr", "name": "云端语音转写", "status": "ready" if cloud["asr"] else "not_ready",
             "description": "阿里云Qwen-Audio-3.1-ASR；需明确同意外发并校对。浏览器录音转换需FFmpeg，无FFmpeg可用16kHz单声道PCM WAV；已配置不代表已验证连接",
             "available": cloud["asr"], "configured": cloud["asr_configured"], "sdk_available": cloud["asr_sdk"],
             "ffmpeg_available": cloud["ffmpeg"], "connection": "unverified"},
            {"id": "gis_crop_model", "name": "GIS 与作物模型", "status": "not_ready", "description": "未接入专业计算", "available": False},
        ]}

    def context(self, uid: str) -> dict[str, list[dict[str, Any]]]:
        return self.store.context(uid)

    def create_draft(self, uid: str, sid: str, text: str = "", attachment_ids: list[str] | None = None,
                     plot_id: str | None = None, season_id: str | None = None, mode: str = "append",
                     context: dict[str, Any] | None = None) -> DraftResponse:
        if not uid or not sid:
            raise AgriError("用户和会话标识不能为空", code="invalid_identity", status=400)
        if mode not in ("append", "initial"):
            raise AgriError("未知的农事记录模式", code="invalid_mode", status=400)
        if attachment_ids is not None and not isinstance(attachment_ids, list):
            raise AgriError("附件引用必须是数组", code="invalid_payload", status=400)
        if len(attachment_ids or []) > MAX_DRAFT_ATTACHMENTS:
            raise AgriError("单次解析最多引用 5 个附件", code="parse_input_too_large", status=422,
                            details={"max_attachments": MAX_DRAFT_ATTACHMENTS})
        requested_plot = bool(plot_id or (context or {}).get("plot_name"))
        requested_season = bool(season_id or (context or {}).get("season_label"))
        now = self._now()
        try:
            plot_id, season_id = self.store.ensure_context(uid, plot_id, season_id, context, now)
        except ValueError as exc:
            raise AgriError(str(exc), code="context_conflict", status=409) from exc
        context_snapshot = dict(context or {})
        context_snapshot.setdefault("season_label", "未指定作季")
        context_snapshot["__season_version"] = self.store.season_version(uid, season_id)
        context_snapshot["__plot_selected"] = requested_plot
        context_snapshot["__season_selected"] = requested_season
        raw_inputs = [text] if text else []
        sources = []
        if text:
            sources.append(SourceReference(kind="text", raw=text).model_dump(mode="json"))
        for aid in attachment_ids or []:
            attachment = self.store.get_attachment(uid, aid)
            if not attachment or attachment["session_id"] != sid:
                raise AgriError("附件不存在或不属于当前用户/会话", code="attachment_not_found", status=404)
            metadata = attachment.get("metadata", {})
            if metadata.get("review_required") and attachment["status"] != "transcript_reviewed":
                raise AgriError("请先校对并保存云端识别文字，再作为农事来源", code="attachment_not_reviewed", status=422)
            is_reviewed_transcript = attachment["status"] == "transcript_reviewed" and attachment.get("text")
            source_raw = attachment["text"] if is_reviewed_transcript else attachment["filename"]
            sources.append(SourceReference(kind="transcript" if is_reviewed_transcript else "attachment",
                                           raw=source_raw, attachment_id=aid,
                                           processor=metadata.get("processor"), reviewed=bool(is_reviewed_transcript)).model_dump(mode="json"))
            for segment in metadata.get("segments", []):
                sources.append(SourceReference(kind="attachment", attachment_id=aid,
                    processor=metadata.get("processor"), **{key: value for key, value in segment.items()
                        if key in {"raw", "page", "sheet", "cell_range", "start_seconds", "end_seconds"}}).model_dump(mode="json"))
            if attachment.get("text") is not None and attachment["text"] not in raw_inputs:
                raw_inputs.append(attachment["text"])
        draft_id = str(uuid.uuid4())
        draft_data = {"record": {}, "events": []}
        field_meta = {}
        self._apply_context_profile(draft_data, field_meta, context or {})
        if requested_season:
            field_meta["context.season_label"] = {
                "state": "known", "source": "context", "raw": str(context_snapshot["season_label"]),
                "value": context_snapshot["season_label"]}
        row = {"id": draft_id, "user_id": uid, "session_id": sid, "plot_id": plot_id, "season_id": season_id,
               "revision": 1, "status": "draft", "mode": mode,
               "data": draft_data, "field_meta": field_meta, "sources": sources,
               "raw_inputs": raw_inputs, "questions": [], "errors": [], "warnings": [],
               "context": context_snapshot, "created_at": now, "updated_at": now}
        row["questions"] = self._questions(row["data"], row["field_meta"], mode, context_snapshot)
        self.store.insert_draft(row)
        return self._draft_response(row)

    def get_draft(self, uid: str, did: str) -> DraftResponse:
        row = self.store.get_draft(uid, did)
        if not row:
            raise AgriError("草稿不存在", code="draft_not_found", status=404)
        return self._draft_response(row)

    def list_drafts(self, uid: str, sid: str | None = None) -> dict[str, list[DraftResponse]]:
        return {"drafts": [self._draft_response(row) for row in self.store.list_drafts(uid, sid)]}

    def update_draft(self, uid: str, did: str, revision: int, patch: dict[str, Any], *,
                     _parse_conflicts: list[dict[str, Any]] | None = None) -> DraftResponse:
        current = self.store.get_draft(uid, did)
        if not current:
            raise AgriError("草稿不存在", code="draft_not_found", status=404)
        if current["revision"] != revision:
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409,
                            details={"revision": current["revision"]})
        if "patch" in patch and isinstance(patch["patch"], dict):
            patch = patch["patch"]
        data = patch.get("data", patch)
        if not isinstance(data, dict):
            raise AgriError("草稿数据必须为对象", code="invalid_payload", status=400)
        merged = dict(current["data"])
        if "record" in data or "events" in data or "fields" in data:
            for key in ("record", "events"):
                if key in data:
                    merged[key] = data[key]
        else:
            # Legacy callers may pass a record body directly.
            merged["record"] = data
        context = dict(current["context"])
        context_patch = patch.get("context", {})
        if context_patch:
            if not isinstance(context_patch, dict):
                raise AgriError("草稿上下文必须是对象", code="invalid_payload", status=400)
            for key in ("plot_name", "area_mu", "crop_type", "season_label"):
                if key in context_patch and context_patch[key] != context.get(key):
                    raise AgriError("地块或作季须在创建草稿前选择，不能仅修改草稿上下文",
                                    code="context_conflict", status=409)
            context.update(context_patch)
        field_meta = dict(current["field_meta"])
        extracted_fields = data.get("fields", {})
        for supplied_meta in (patch.get("field_meta", {}), patch.get("fields", {}), extracted_fields):
            field_meta.update(self._validated_field_meta(supplied_meta))
        self._apply_context_profile(merged, field_meta, context)
        self._resolve_answered_fields(merged, field_meta)
        sources = list(current["sources"])
        for source in patch.get("sources", []):
            sources.append(dict(source))
        raw_inputs = list(current["raw_inputs"])
        for raw in patch.get("raw_inputs", []):
            if raw and raw not in raw_inputs:
                raw_inputs.append(str(raw))
        raw_events = merged.get("events", [])
        prior_event_ids = {self._event_signature(event): event.get("id")
                           for event in current["data"].get("events", [])
                           if isinstance(event, dict) and event.get("id")}
        events = []
        for event in raw_events if isinstance(raw_events, list) else []:
            if not isinstance(event, dict):
                events.append(event)
                continue
            item = dict(event)
            item.setdefault("id", prior_event_ids.get(self._event_signature(item)) or str(uuid.uuid4()))
            events.append(item)
        if isinstance(raw_events, list):
            merged["events"] = self._validated_events(
                events, field_meta, self._record_area(merged.get("record", {})), strict=False)
        warnings = self._warning_rows(merged.get("record", {}))
        all_questions = self._all_questions(merged, field_meta, current["mode"], context)
        conflict_questions = []
        for conflict in _parse_conflicts or []:
            field = conflict["field"]
            message = (f"文本提取结果与表单值不一致（表单：{conflict['current']!r}；"
                       f"文本：{conflict['extracted']!r}），已保留表单值，请核对。")
            conflict_questions.append({"field": field, "message": message})
            warnings.append({"field": field, "message": message})
        questions = (conflict_questions + [question for question in all_questions
                                           if question.get("field") not in
                                           {item["field"] for item in conflict_questions}])[:MAX_QUESTIONS_PER_TURN]
        merged_validation = {"status": "draft", "mode": current["mode"], "data": merged,
                             "field_meta": field_meta, "sources": sources, "raw_inputs": raw_inputs,
                             "questions": questions, "errors": [],
                             "warnings": warnings, "context": context}
        try:
            updated = self.store.update_draft(uid, did, revision, merged_validation, self._now())
        except (TypeError, ValueError) as exc:
            raise AgriError("草稿含有无效或非有限 JSON 值", code="invalid_payload", status=422) from exc
        if not updated:
            latest = self.store.get_draft(uid, did)
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409,
                            details={"revision": latest["revision"] if latest else None})
        updated["possible_duplicates"] = self._possible_duplicates(
            uid, updated["data"].get("events", []), current["plot_id"], current["season_id"])
        return self._draft_response(updated)

    def reply_draft(self, uid: str, did: str, revision: int, text: str,
                    config: dict[str, Any] | None = None) -> DraftResponse:
        if not text.strip():
            raise AgriError("补充内容不能为空", code="empty_reply", status=400)
        draft = self.get_draft(uid, did)
        if draft["revision"] != revision:
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409)
        source = SourceReference(kind="text", raw=text).model_dump(mode="json")
        return self.update_draft(uid, did, revision, {"data": draft["data"],
                                 "sources": [source], "raw_inputs": [text]})

    def parse_draft(self, uid: str, did: str, revision: int,
                    config: dict[str, Any] | None = None) -> DraftResponse:
        draft = self.get_draft(uid, did)
        if draft["revision"] != revision:
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409)
        text = "\n".join(self.store.get_draft(uid, did).get("raw_inputs", []))
        if not text:
            raise AgriError("草稿没有可解析的原始文本", code="empty_source", status=400)
        if len(text) > MAX_PARSE_CHARS:
            raise AgriError("合并后的解析输入超过 32K 字符限制", code="parse_input_too_large", status=422,
                            details={"max_chars": MAX_PARSE_CHARS, "actual_chars": len(text)})
        try:
            parsed = self.extractor.extract(text, model=(config or {}).get("model"), config=config or {})
        except Exception as exc:
            raise AgriError(f"农事提取失败：{exc}", code="extraction_failed", status=502) from exc
        if not isinstance(parsed, dict):
            raise AgriError("模型返回内容不是 JSON 对象", code="invalid_model_output", status=422)
        current_data = draft.get("data", {})
        parsed_data = dict(parsed)
        conflicts: list[dict[str, Any]] = []
        current_record = current_data.get("record", {}) if isinstance(current_data, dict) else {}
        parsed_record = parsed_data.get("record")
        if isinstance(current_record, dict) and isinstance(parsed_record, dict):
            parsed_data["record"] = self._merge_extracted_record(
                current_record, parsed_record, conflicts)
        elif not isinstance(parsed_record, dict) and isinstance(current_record, dict):
            parsed_data["record"] = current_record
        current_events = current_data.get("events", []) if isinstance(current_data, dict) else []
        if isinstance(current_events, list):
            if isinstance(parsed_data.get("events"), list):
                parsed_data["events"] = self._merge_extracted_events(current_events, parsed_data["events"])
            else:
                parsed_data["events"] = current_events
        parsed_data["fields"] = self._merge_extracted_field_meta(
            draft.get("field_meta", {}), current_data, parsed_data.pop("field_meta", {}),
            parsed_data.get("fields", {}))
        # Parsing produces only a draft update. It never writes a confirmed record.
        return self.update_draft(uid, did, revision, {"data": parsed_data}, _parse_conflicts=conflicts)

    @classmethod
    def _merge_extracted_record(cls, current: dict[str, Any], extracted: dict[str, Any],
                                conflicts: list[dict[str, Any]], path: str = "record") -> dict[str, Any]:
        merged = dict(current)
        for key, model_value in extracted.items():
            field_path = f"{path}.{key}"
            if key not in current or current[key] is None or current[key] == "":
                merged[key] = model_value
                continue
            farmer_value = current[key]
            if isinstance(farmer_value, dict) and isinstance(model_value, dict):
                merged[key] = cls._merge_extracted_record(farmer_value, model_value, conflicts, field_path)
            elif isinstance(farmer_value, list) and isinstance(model_value, list):
                values = list(farmer_value)
                seen = {json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)
                        for item in values}
                for item in model_value:
                    signature = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)
                    if signature not in seen:
                        values.append(item)
                        seen.add(signature)
                merged[key] = values
            elif model_value is None or model_value == "" or farmer_value == model_value:
                continue
            else:
                conflicts.append({"field": field_path, "current": farmer_value,
                                  "extracted": model_value})
        return merged

    @classmethod
    def _merge_extracted_events(cls, current: list[Any], extracted: list[Any]) -> list[Any]:
        events = [dict(event) if isinstance(event, dict) else event for event in current]
        incoming = []
        groups: dict[tuple[str, str], int] = {}
        for raw_event in extracted:
            if not isinstance(raw_event, dict):
                incoming.append(raw_event)
                continue
            event = dict(raw_event)
            event.pop("id", None)
            if event.get("category") == "plant_protection":
                event["category"] = "protection"
            if event.get("category") == "fertilization":
                for alias, target in (("product_name", "fertilizer_type"),
                                      ("method", "application_method"),
                                      ("product_amount_raw", "amount_raw")):
                    cls._move_event_alias(event, alias, target)
            incoming.append(event)
            group = (str(event.get("category")), str(event.get("date")))
            groups[group] = groups.get(group, 0) + 1
        for event in incoming:
            if not isinstance(event, dict):
                events.append(event)
                continue
            group = (str(event.get("category")), str(event.get("date")))
            matches = [index for index, previous in enumerate(events)
                       if isinstance(previous, dict) and cls._event_update_matches(
                           previous, event, allow_raw_change=groups[group] == 1)]
            if len(matches) != 1:
                events.append(event)
                continue
            previous = events[matches[0]]
            updates = {key: value for key, value in event.items() if key != "raw"
                       and cls._event_has_value(value) and not cls._event_has_value(previous.get(key))}
            previous.update(updates)
            if updates and cls._event_has_value(event.get("raw")):
                # Original expressions remain in draft raw_inputs and authenticated sources.
                previous["raw"] = event["raw"]
        return events

    @staticmethod
    def _event_has_value(value: Any) -> bool:
        return AgriService._has_field_value(value) and value != "unknown"

    @classmethod
    def _event_update_matches(cls, current: dict[str, Any], incoming: dict[str, Any], *,
                              allow_raw_change: bool) -> bool:
        category = current.get("category")
        if not isinstance(category, str) or category not in _EVENT_FIELDS or category != incoming.get("category"):
            return False
        compared = dict(incoming)
        if category == "protection" and "amount_raw" in incoming:
            compared.setdefault("dosage", incoming["amount_raw"])
        for key in current.keys() & compared.keys() - {"id", "raw"}:
            if cls._event_has_value(current[key]) and cls._event_has_value(compared[key]) and current[key] != compared[key]:
                return False
        old_raw = re.sub(r"\s+", "", str(current.get("raw") or ""))
        new_raw = re.sub(r"\s+", "", str(incoming.get("raw") or ""))
        same_date = cls._event_has_value(current.get("date")) and current.get("date") == incoming.get("date")
        same_raw = bool(old_raw) and old_raw == new_raw
        if not same_date and not same_raw:
            return False
        if old_raw == new_raw:
            return True
        if not allow_raw_change:
            return False
        details = {"fertilization": ("period", "fertilizer_type"), "irrigation": ("operation_type",),
                   "protection": ("target", "pesticide_name"),
                   "observation": ("growth_stage_or_leaf_age", "observation_notes")}[category]
        quantity = {"fertilization": ("amount_raw", "amount_kg_per_mu"),
                    "irrigation": ("amount_raw", "amount_mm", "water_depth", "drainage_depth"),
                    "protection": ("amount_raw", "dosage", "dosage_kg_per_mu"),
                    "observation": ()}[category]
        fills_detail = any(not cls._event_has_value(current.get(key)) and cls._event_has_value(incoming.get(key))
                           for key in ("date", *details))
        fills_quantity = bool(quantity) and not any(cls._event_has_value(current.get(key)) for key in quantity) \
            and any(cls._event_has_value(incoming.get(key)) for key in quantity)
        return fills_detail or fills_quantity

    @classmethod
    def _merge_extracted_field_meta(cls, current: Any, current_data: Any,
                                    extracted_meta: Any, extracted_fields: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(current, dict):
            current = {}
        model_meta: dict[str, Any] = {}
        for values in (extracted_meta, extracted_fields):
            if isinstance(values, dict):
                model_meta.update(values)
        merged: dict[str, dict[str, Any]] = {}
        server_sources = {"context", "manual", "farmer_reported", "retrieved", "default", "derived", "unknown"}
        for path, raw_meta in model_meta.items():
            current_meta = current.get(path)
            current_value = cls._field_value(current_data, path)
            if cls._has_field_value(current_value):
                continue
            if isinstance(current_meta, dict) and (
                    current_meta.get("state") == "known" or current_meta.get("source") in server_sources):
                continue
            if not isinstance(raw_meta, dict):
                continue
            model_field_meta = dict(raw_meta)
            if model_field_meta.get("source") != "transcript":
                model_field_meta.pop("source", None)
            try:
                validated = cls._validated_field_meta({path: model_field_meta})
            except AgriError:
                continue
            merged.update(validated)
        return merged

    @staticmethod
    def _has_field_value(value: Any) -> bool:
        return value is not None and (not isinstance(value, str) or bool(value.strip()))

    @staticmethod
    def _field_value(data: Any, path: str) -> Any:
        if not isinstance(data, dict) or not isinstance(path, str):
            return None
        if path.startswith("record."):
            value = data.get("record")
            components = path[len("record."):].split(".")
        elif path.startswith("events["):
            value = data
            components = path.split(".")
        elif path.startswith("context."):
            value = data.get("context")
            components = path[len("context."):].split(".")
        else:
            value = data.get("record")
            components = path.split(".")
        for component in components:
            match = re.fullmatch(r"([^\[\]]+)(?:\[(\d+)\])?", component)
            if not match:
                return None
            key, index = match.groups()
            if isinstance(value, dict):
                value = value.get(key)
            else:
                return None
            if index is not None:
                position = int(index)
                if not isinstance(value, list) or position >= len(value):
                    return None
                value = value[position]
        return value

    def cancel_draft(self, uid: str, did: str, revision: int | None = None) -> DraftResponse:
        current = self.store.get_draft(uid, did)
        if not current:
            raise AgriError("草稿不存在", code="draft_not_found", status=404)
        if revision is not None and current["revision"] != revision:
            raise AgriError("草稿版本冲突", code="revision_conflict", status=409)
        values = {key: current[key] for key in ("data", "field_meta", "sources", "raw_inputs", "questions", "errors", "warnings", "context")}
        values.update(status="cancelled", mode=current["mode"])
        updated = self.store.update_draft(uid, did, current["revision"], values, self._now())
        if not updated:
            raise AgriError("草稿状态已变化", code="revision_conflict", status=409)
        return self._draft_response(updated)

    def confirm_draft(self, uid: str, did: str, revision: int | None = None,
                      *, acknowledge_warnings: bool = False, acknowledge_unknown: bool = False,
                      allow_duplicate: bool = False, expected_version: int | None = None,
                      confirm_warnings: bool | None = None,
                      confirm_possible_duplicates: bool | None = None) -> RecordResponse:
        # Compatibility aliases ease integration while the web adapter moves to revision terminology.
        if revision is None:
            revision = expected_version
        if confirm_warnings is not None:
            acknowledge_warnings = confirm_warnings
        if confirm_possible_duplicates is not None:
            allow_duplicate = confirm_possible_duplicates
        draft = self.store.get_draft(uid, did)
        if not draft:
            raise AgriError("草稿不存在", code="draft_not_found", status=404)
        if draft["status"] == "confirmed" and draft.get("record_id"):
            existing = self.store.get_record(uid, draft["record_id"])
            if existing:
                return RecordResponse(existing)
        if revision is None or draft["revision"] != revision:
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409,
                            details={"revision": draft["revision"]})
        data = draft["data"]
        field_meta = dict(draft["field_meta"])
        events = self._validated_events(data.get("events", []), field_meta,
                                        self._record_area(data.get("record", {})), strict=True)
        raw_record = self._record_with_events(data.get("record", {}), events)
        raw_record = self._preserve_incomplete_dates(raw_record, field_meta)
        has_profile_data = self._has_meaningful_value(
            {key: value for key, value in raw_record.items() if key != "contact"}
        ) if isinstance(raw_record, dict) else False
        if not events and not has_profile_data:
            raise AgriError("草稿没有可确认的调查信息或农事事件", code="empty_confirmation", status=422)
        unknowns = [path for path, meta in field_meta.items()
                    if isinstance(meta, dict) and meta.get("state") in ("unknown", "unrecorded", "not_implemented")]
        if unknowns and not acknowledge_unknown:
            raise AgriError("存在未知、未记录或未实施字段，请明确确认后保存", code="unknowns_unacknowledged", status=422,
                            details={"fields": unknowns})
        all_questions = self._all_questions(data, field_meta, draft["mode"], draft["context"])
        for question in draft["questions"]:
            if "文本提取结果与表单值不一致" in question.get("message", "") \
                    and not any(item.get("field") == question.get("field") for item in all_questions):
                all_questions.append(question)
        displayed_fields = {question.get("field") for question in draft["questions"]}
        unanswered = []
        for question in all_questions:
            field = question.get("field")
            if field not in displayed_fields:
                unanswered.append(question)
                continue
            meta = field_meta.get(field, {}) if isinstance(field, str) else {}
            is_explicit_unknown = isinstance(meta, dict) and meta.get("state") in (
                "unknown", "unrecorded", "not_implemented")
            if isinstance(field, str) and re.fullmatch(r"events\[\d+\]\.period", field) \
                    and isinstance(meta, dict) and meta.get("source") == "unknown":
                is_explicit_unknown = False
            if not (acknowledge_unknown and is_explicit_unknown):
                unanswered.append(question)
        if unanswered:
            raise AgriError("仍有必需问题未回答；不记得的字段可明确标记未知后确认",
                            code="questions_unanswered", status=422,
                            details={"questions": unanswered})
        crop_meta = field_meta.get("basic_info.crop_type")
        basic_info = raw_record.get("basic_info") if isinstance(raw_record, dict) else None
        if acknowledge_unknown and isinstance(basic_info, dict) and basic_info.get("crop_type") == "wheat" \
                and isinstance(crop_meta, dict) and crop_meta.get("state") in ("unknown", "unrecorded"):
            raw_record = dict(raw_record)
            raw_record["basic_info"] = dict(basic_info)
            raw_record["basic_info"]["crop_type"] = None
        try:
            record = validate_record(raw_record)
        except AgriError as exc:
            raise AgriError(str(exc), code="hard_validation", status=422) from exc
        warnings = self._warning_rows(record)
        if warnings and not acknowledge_warnings:
            raise AgriError("存在软警告，请核对并明确确认后保存", code="warnings_unacknowledged", status=422,
                            details={"warnings": warnings})
        duplicates = self._possible_duplicates(uid, events, draft["plot_id"], draft["season_id"])
        if duplicates and not allow_duplicate:
            raise AgriError("发现疑似重复农事事件，请核对；如为另一次真实操作请明确允许", code="possible_duplicate", status=409,
                            details={"events": duplicates})
        season_meta = field_meta.get("context.season_label")
        if isinstance(season_meta, dict) and season_meta.get("state") in (
                "unknown", "unrecorded", "not_implemented"):
            season_meta["source"] = "unknown"
        payload = {"record": record, "events": events, "field_meta": field_meta,
                   "context": {key: value for key, value in draft["context"].items() if not key.startswith("__")}}
        saved, outcome = self.store.confirm(uid, did, revision, payload, events, self._now())
        if outcome == "missing":
            raise AgriError("草稿不存在", code="draft_not_found", status=404)
        if outcome == "season_conflict":
            raise AgriError("作季或地块信息已被其他记录更新，请刷新上下文并核对", code="season_conflict", status=409)
        if outcome == "conflict" or not saved:
            raise AgriError("草稿版本冲突，请重新加载后核对", code="revision_conflict", status=409)
        return RecordResponse(saved)

    def list_records(self, uid: str, plot_id: str | None = None,
                     season_id: str | None = None) -> dict[str, list[RecordResponse]]:
        return {"records": [RecordResponse(r) for r in self.store.list_records(uid, plot_id, season_id)]}

    def get_record(self, uid: str, rid: str) -> dict[str, Any]:
        record = self.store.get_record(uid, rid)
        if not record:
            raise AgriError("农事记录不存在", code="record_not_found", status=404)
        return record

    def export_record(self, uid: str, rid: str) -> dict[str, Any]:
        return self.get_record(uid, rid)

    def upload_attachment(self, uid: str, sid: str, filename: str, content_type: str,
                          data_base64: str) -> dict[str, Any]:
        if not isinstance(data_base64, str) or len(data_base64) > 12 * 1024 * 1024:
            raise AgriError("附件上传请求超过 12MB 限制", code="attachment_too_large", status=413)
        try:
            data = base64.b64decode(data_base64, validate=True)
        except (ValueError, TypeError) as exc:
            raise AgriError("附件不是有效 base64 数据", code="invalid_attachment", status=400) from exc
        return self.save_attachment(uid, filename, data, media_type=content_type, session_id=sid)

    def save_attachment(self, uid: str, filename: str, data: bytes, *, media_type: str,
                        session_id: str = "") -> dict[str, Any]:
        if not isinstance(data, bytes):
            raise AgriError("附件内容必须为 bytes", code="invalid_attachment", status=400)
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise AgriError("附件解码后超过 8MB 限制", code="attachment_too_large", status=413)
        ext = Path(filename or "").suffix.lower()
        media_parts = media_type.split(";") if isinstance(media_type, str) else []
        normalized_media_type = media_parts[0].strip().lower() if media_parts else ""
        if normalized_media_type.startswith("audio/") and any(
                not part.strip().lower().startswith("codecs=") for part in media_parts[1:]):
            raise AgriError("音频 MIME 参数无效", code="unsupported_attachment_type", status=415)
        content_type_exts = _ALLOWED_MIME.get(normalized_media_type, set())
        guessed_type = mimetypes.guess_type("file" + ext)[0]
        mime_mismatch = (not normalized_media_type.startswith("audio/")
                         and guessed_type not in (None, normalized_media_type))
        if not ext or ext not in content_type_exts or mime_mismatch:
            raise AgriError("附件扩展名与允许类型不匹配", code="unsupported_attachment_type", status=415)
        if not uid:
            raise AgriError("缺少用户身份", code="invalid_identity", status=400)
        aid = str(uuid.uuid4())
        storage_name = f"{aid}{ext}"
        path = self.store.attachments_dir / storage_name
        try:
            self.media.write(storage_name, data)
        except OSError as exc:
            raise AgriError("附件保存失败", code="attachment_storage_error", status=500) from exc
        text = self.media.extract_text(filename, data)
        state = "text_extracted" if text is not None else "uploaded_pending"
        row = {"id": aid, "user_id": uid, "session_id": session_id,
               "filename": Path(filename).name[:255], "content_type": normalized_media_type,
               "size": len(data), "storage_name": storage_name, "status": state,
               "text": text, "created_at": self._now()}
        try:
            self.store.put_attachment(row)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        if ext in {".pdf", ".xlsx"}:
            try:
                return self.extract_attachment(uid, aid)
            except AgriError:
                return self.get_attachment_metadata(uid, aid)
        return self.get_attachment_metadata(uid, aid)

    @staticmethod
    def _attachment_response(row: dict[str, Any]) -> dict[str, Any]:
        return {"attachment": {key: row[key] for key in
            ("id", "session_id", "filename", "content_type", "size", "status", "text", "metadata")}}

    def _attachment_row(self, uid: str, aid: str) -> dict[str, Any]:
        row = self.store.get_attachment(uid, aid)
        if not row:
            raise AgriError("附件不存在", code="attachment_not_found", status=404)
        return row

    def get_attachment_metadata(self, uid: str, aid: str) -> dict[str, Any]:
        return self._attachment_response(self._attachment_row(uid, aid))

    def get_attachment(self, uid: str, aid: str) -> dict[str, Any]:
        row = self._attachment_row(uid, aid)
        result = self._attachment_response(row)
        result["data"] = self.media.read(row["storage_name"])
        return result

    def read_attachment(self, uid: str, aid: str) -> bytes:
        return self.get_attachment(uid, aid)["data"]

    def _process_attachment(self, uid: str, row: dict[str, Any], processor: str, process) -> dict[str, Any]:
        if row["status"] in {"transcript_reviewed", "text_extracted", "transcribed_unreviewed", "vision_unreviewed"}:
            return self._attachment_response(row)
        token = str(uuid.uuid4())
        if not self.store.claim_attachment(uid, row["id"], token, row["status"]):
            raise AgriError("附件正在处理或已更新，请稍后查看", code="attachment_busy", status=409)
        metadata = {"processor": processor, "review_required": processor.startswith("cloud_"), "reviewed": False}
        try:
            result = process(self.media.read(row["storage_name"]))
            metadata.update({key: value for key, value in result.items() if key not in {"text", "status"}})
            metadata["original_text"] = result["text"]
            updated = self.store.finish_attachment(uid, row["id"], token, result["text"], result["status"], metadata)
        except Exception as exc:
            error = exc if isinstance(exc, AgriError) else AgriError("附件处理失败，原文件已保留", code="attachment_processing_failed", status=422)
            metadata.update(error.details)
            metadata.update({"error": error.message, "error_code": error.code, "complete": False})
            partial = error.details.get("partial_text")
            status = "recognition_partial" if partial else "not_ready" if error.code.endswith("not_ready") else "processing_failed"
            updated = self.store.finish_attachment(uid, row["id"], token, partial, status, metadata)
            if updated is None:
                raise AgriError("附件文字已被修改，未覆盖人工校对", code="attachment_changed", status=409) from None
            raise error from (exc if error is not exc else None)
        if updated is None:
            raise AgriError("附件文字已被修改，未覆盖人工校对", code="attachment_changed", status=409)
        return self._attachment_response(updated)

    def extract_attachment(self, uid: str, aid: str, config: dict[str, Any] | None = None, *,
                           cloud_consent: bool = False) -> dict[str, Any]:
        row = self._attachment_row(uid, aid)
        if row["content_type"].startswith("image/"):
            if cloud_consent is not True:
                raise AgriError("图片需发送到智谱，请先明确同意云端识别", code="cloud_consent_required", status=422)
            if not cloud_media.api_key(config):
                raise AgriError("请配置智谱Key后再识别图片", code="cloud_not_configured", status=503)
            return self._process_attachment(uid, row, "cloud_vision",
                lambda data: cloud_media.understand_image(data, config or {}))
        suffix = Path(row["filename"]).suffix.lower()
        if suffix not in {".pdf", ".xlsx"}:
            raise AgriError("该附件不支持文档或图片提取", code="unsupported_extraction", status=415)
        return self._process_attachment(uid, row, "pdf_local" if suffix == ".pdf" else "xlsx_local",
            lambda data: documents.extract_document(row["filename"], data))

    def transcribe_attachment(self, uid: str, aid: str, config: dict[str, Any] | None = None, *,
                              cloud_consent: bool = False) -> dict[str, Any]:
        row = self._attachment_row(uid, aid)
        if not row["content_type"].startswith("audio/"):
            raise AgriError("该附件不是可转写的音频", code="unsupported_transcription", status=415)
        if cloud_consent is not True:
            raise AgriError("录音需发送到阿里云，请先明确同意云端转写", code="cloud_consent_required", status=422)
        if not cloud_media.asr_api_key(config):
            raise AgriError("请配置DashScope Key后再转写录音", code="cloud_not_configured", status=503)
        return self._process_attachment(uid, row, "cloud_asr",
            lambda data: cloud_media.transcribe(row["filename"], data, config or {}))

    def set_transcript(self, uid: str, aid: str, text: str) -> dict[str, Any]:
        if not text.strip():
            raise AgriError("校对后的文本不能为空", code="empty_transcript", status=400)
        if len(text) > MAX_PARSE_CHARS:
            raise AgriError("校对文字超过32K字符，请拆分来源", code="parse_input_too_large", status=413)
        row = self.store.update_transcript(uid, aid, text, "transcript_reviewed")
        if not row:
            raise AgriError("附件不存在", code="attachment_not_found", status=404)
        return self._attachment_response(row)

    @staticmethod
    def _record_area(record: Any) -> float | None:
        if not isinstance(record, dict):
            return None
        basic = record.get("basic_info", {})
        area = basic.get("area_mu") if isinstance(basic, dict) else None
        if area is None:
            return None
        try:
            value = float(area)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if math.isfinite(value) and value > 0 else None

    @staticmethod
    def _apply_context_profile(data: dict[str, Any], field_meta: dict[str, Any],
                               context: dict[str, Any]) -> None:
        record = data.setdefault("record", {})
        if not isinstance(record, dict):
            raise AgriError("农事档案必须是对象", code="invalid_payload", status=400)
        basic = record.setdefault("basic_info", {})
        if not isinstance(basic, dict):
            raise AgriError("基本信息必须是对象", code="invalid_payload", status=400)
        mappings = (("area_mu", "basic_info.area_mu"),
                    ("crop_type", "basic_info.crop_type"),
                    ("plot_name", "basic_info.management_zone"))
        for source_key, field in mappings:
            value = context.get(source_key)
            if value is None or value == "":
                continue
            target_key = field.rsplit(".", 1)[1]
            existing = basic.get(target_key)
            equal = existing == value
            if source_key == "area_mu" and existing is not None:
                try:
                    equal = math.isclose(float(existing), float(value), rel_tol=1e-9)
                except (TypeError, ValueError, OverflowError):
                    equal = False
            if existing is not None and not equal:
                raise AgriError(f"上下文 {source_key} 与农事档案 {field} 冲突",
                                code="context_conflict", status=409,
                                details={"field": field, "context_value": value, "record_value": existing})
            if existing is None:
                basic[target_key] = value
            meta = field_meta.get(field)
            if existing is None or not isinstance(meta, dict) or meta.get("state") in (
                    "unknown", "unrecorded", "not_implemented"):
                field_meta[field] = {"state": "known", "source": "context",
                                     "raw": str(value), "value": value}

    @staticmethod
    def _resolve_answered_fields(data: dict[str, Any], field_meta: dict[str, Any]) -> None:
        record = data.get("record", {})
        for path, meta in field_meta.items():
            if not isinstance(meta, dict) or meta.get("state") not in (
                    "unknown", "unrecorded", "not_implemented"):
                continue
            if path.startswith("context."):
                value = data.get("context", {}).get(path.split(".", 1)[1]) \
                    if isinstance(data.get("context"), dict) else None
            elif path.startswith("events["):
                match = re.match(r"events\[(\d+)\]\.(.+)", path)
                events = data.get("events", [])
                value = None
                if match and isinstance(events, list) and int(match.group(1)) < len(events):
                    value = events[int(match.group(1))]
                    for component in match.group(2).split("."):
                        value = value.get(component) if isinstance(value, dict) else None
            else:
                record_path = path.split(".", 1)[1] if path.startswith("record.") else path
                value = record
                for component in record_path.split("."):
                    if isinstance(value, dict):
                        value = value.get(component)
                    elif isinstance(value, list):
                        match = re.fullmatch(r"(\w+)\[(\d+)\]", component)
                        value = value[int(match.group(2))] if match and int(match.group(2)) < len(value) else None
                    else:
                        value = None
                if isinstance(value, dict):
                    value = None
            is_unknown_marker = isinstance(value, str) and value.strip().lower() == "unknown"
            normalized_path = path.removeprefix("record.")
            is_unresolved_wheat = normalized_path == "basic_info.crop_type" and value == "wheat"
            is_preserved_unknown_date = path.rsplit(".", 1)[-1].endswith("date") and value == meta.get("raw")
            if value is not None and not is_unknown_marker and not is_unresolved_wheat \
                    and not is_preserved_unknown_date and (not isinstance(value, str) or value.strip()):
                meta["state"] = "known"

    @staticmethod
    def _preserve_incomplete_dates(record: Any, field_meta: dict[str, Any]) -> Any:
        if not isinstance(record, dict):
            return record
        result = dict(record)
        for path, meta in field_meta.items():
            if not isinstance(meta, dict) or meta.get("precision") in (None, "day") \
                    or meta.get("state") not in ("unknown", "unrecorded"):
                continue
            raw = meta.get("raw")
            if not isinstance(raw, str) or not raw.strip():
                continue
            record_path = path.removeprefix("record.")
            parts = record_path.split(".")
            parent: Any = result
            valid_path = True
            for component in parts[:-1]:
                match = re.fullmatch(r"([^\[\]]+)(?:\[(\d+)\])?", component)
                if not match:
                    valid_path = False
                    break
                key, index = match.groups()
                if isinstance(parent, dict):
                    parent = parent.get(key)
                else:
                    valid_path = False
                    break
                if index is not None:
                    position = int(index)
                    if not isinstance(parent, list) or position >= len(parent):
                        valid_path = False
                        break
                    parent = parent[position]
            if not valid_path:
                continue
            match = re.fullmatch(r"([^\[\]]+)(?:\[(\d+)\])?", parts[-1])
            if not match:
                continue
            key, index = match.groups()
            if index is None and isinstance(parent, dict) and parent.get(key) in (None, raw):
                parent[key] = None
            elif index is not None and isinstance(parent, dict):
                values = parent.get(key)
                position = int(index)
                if isinstance(values, list) and position < len(values) and values[position] == raw:
                    values[position] = None
        return result

    @staticmethod
    def _validated_events(value: Any, field_meta: dict[str, Any],
                          area_mu: float | None = None, *, strict: bool = True) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            raise AgriError("农事事件必须是数组", code="invalid_events", status=422)
        events = []
        category_aliases = {"plant_protection": "protection"}
        for index, raw_event in enumerate(value):
            if not isinstance(raw_event, dict):
                if strict:
                    raise AgriError(f"第{index + 1}条农事事件必须是对象", code="invalid_events", status=422)
                events.append(raw_event)
                continue
            event = dict(raw_event)
            category = category_aliases.get(event.get("category"), event.get("category"))
            if not isinstance(category, str) or category not in _EVENT_FIELDS:
                if strict:
                    raise AgriError(f"第{index + 1}条农事事件类别无效", code="invalid_events", status=422)
                events.append(event)
                continue
            event["category"] = category
            if "amount_basis" in event and event["amount_basis"] not in ("per_mu", "total", "unknown"):
                raise AgriError("amount_basis 仅支持 per_mu、total 或 unknown", code="invalid_events", status=422)
            if category == "fertilization":
                AgriService._move_event_alias(event, "product_name", "fertilizer_type")
                AgriService._move_event_alias(event, "method", "application_method")
                if "product_amount_raw" in event:
                    if "amount_raw" in event and event["amount_raw"] != event["product_amount_raw"]:
                        raise AgriError("产品原始用量字段冲突", code="invalid_events", status=422)
                    event.setdefault("amount_raw", event["product_amount_raw"])
                period = event.get("period")
                period = {"底肥": "base", "追肥": "topdress"}.get(period, period)
                if period not in (None, "", "base", "topdress", "unknown"):
                    raise AgriError("施肥事件 period 仅支持 base/topdress/unknown", code="invalid_events", status=422)
                period_was_omitted = period in (None, "")
                if period is not None:
                    event["period"] = period
                if period_was_omitted or period == "unknown":
                    event["period"] = "unknown"
                    period_path = f"events[{index}].period"
                    period_meta = field_meta.get(period_path)
                    period_state = period_meta.get("state") if isinstance(period_meta, dict) else None
                    explicit_unknown_states = ("unknown", "unrecorded", "not_implemented")
                    has_explicit_period_state = period_state in explicit_unknown_states and (
                        not period_was_omitted or period_meta.get("source") != "unknown")
                    if strict and period_state not in explicit_unknown_states:
                        raise AgriError("施肥时期未知时须明确标记 unknown 或 unrecorded", code="invalid_events", status=422)
                    if not strict and period_was_omitted and not has_explicit_period_state:
                        field_meta[period_path] = {
                            "state": "unknown", "raw": "未明确", "value": "unknown",
                            "source": "unknown"}
                    elif not strict and not period_was_omitted and period_state not in explicit_unknown_states:
                        field_meta[period_path] = {
                            "state": "unknown", "raw": "未明确", "value": "unknown",
                            "source": "farmer_reported"}
                ratio = event.get("npk_ratio")
                if ratio is not None:
                    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[-:：]\s*(\d+(?:\.\d+)?)\s*[-:：]\s*(\d+(?:\.\d+)?)\s*", str(ratio))
                    if not match:
                        raise AgriError("肥料 NPK 配比须为 N-P₂O₅-K₂O 三个百分数", code="invalid_events", status=422)
                    ratio_values = [float(item) for item in match.groups()]
                    if any(not math.isfinite(item) or item < 0 or item > 100 for item in ratio_values):
                        raise AgriError("肥料 NPK 配比必须处于 0-100", code="invalid_events", status=422)
                    for key, amount in zip(("n", "p2o5", "k2o"), ratio_values):
                        if key in event and event[key] is not None:
                            supplied = event[key]
                            if isinstance(supplied, bool) or not isinstance(supplied, (int, float)) \
                                    or not math.isfinite(float(supplied)) or float(supplied) != amount:
                                raise AgriError("NPK 配比与单项养分比例冲突或格式无效",
                                                code="invalid_events", status=422)
                        event.setdefault(key, amount)
            elif category == "protection":
                AgriService._move_event_alias(event, "method", "application_method")
                if "amount_raw" in event:
                    AgriService._move_event_alias(event, "amount_raw", "dosage")
                    basis = event.get("amount_basis", "unknown")
                    if basis not in ("per_mu", "total", "unknown"):
                        raise AgriError("amount_basis 仅支持 per_mu、total 或 unknown", code="invalid_events", status=422)
                    field_meta[f"events[{index}].dosage"] = {
                        "state": "known", "raw": str(event["dosage"]), "basis": basis,
                        "source": "farmer_reported"}
            if "amount_raw" in event and category in ("fertilization", "irrigation"):
                raw_amount = event["amount_raw"]
                basis = event.get("amount_basis", "unknown")
                if basis not in ("per_mu", "total", "unknown"):
                    raise AgriError("amount_basis 仅支持 per_mu、total 或 unknown", code="invalid_events", status=422)
                if isinstance(raw_amount, bool) or not isinstance(raw_amount, (str, int, float)):
                    raise AgriError("原始用量必须是文本或数值", code="invalid_events", status=422)
                raw_text = str(raw_amount)
                target = "amount_kg_per_mu" if category == "fertilization" else "amount_mm"
                existing_amount = event.get(target)
                try:
                    measurement = convert_measurement(
                        raw_text, dimension="mass" if category == "fertilization" else "water",
                        basis=basis, area_mu=area_mu)
                except (AgriError, ValueError, TypeError, OverflowError) as exc:
                    raise AgriError(f"第{index + 1}条事件原始用量无效：{exc}",
                                    code="invalid_events", status=422) from exc
                if existing_amount is not None and measurement.value is not None \
                        and not math.isclose(float(existing_amount), measurement.value, rel_tol=1e-9):
                    raise AgriError("原始用量与标准化用量不一致", code="invalid_events", status=422)
                effective_basis = measurement.basis if basis == "unknown" else basis
                event["amount_basis"] = effective_basis
                event[target] = measurement.value
                meta_state = "unknown" if measurement.value is None else "known"
                field_meta[f"events[{index}].{target}"] = {
                    "state": meta_state, "raw": raw_text, "basis": effective_basis,
                    "value": measurement.value, "source": "farmer_reported"}
                if category == "fertilization":
                    event.setdefault("product_amount_raw", raw_text)
            extras = set(event) - _EVENT_FIELDS[category]
            if strict and extras:
                raise AgriError(f"第{index + 1}条{category}事件含不支持字段：{', '.join(sorted(extras))}",
                                code="invalid_events", status=422)
            if strict:
                date_meta = field_meta.get(f"events[{index}].date", {})
                has_unknown_date = (isinstance(date_meta, dict) and date_meta.get("state") == "unknown"
                                    and isinstance(date_meta.get("raw"), str) and bool(date_meta["raw"].strip()))
                if "date" not in event or event["date"] is None:
                    if not has_unknown_date:
                        raise AgriError(f"第{index + 1}条事件日期缺失，须明确标记为未知", code="invalid_events", status=422)
                else:
                    date_value = event["date"]
                    if not isinstance(date_value, str):
                        raise AgriError(f"第{index + 1}条事件日期必须是完整 ISO 日期", code="invalid_events", status=422)
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_value):
                        try:
                            dt.date.fromisoformat(date_value)
                        except ValueError as exc:
                            raise AgriError(f"第{index + 1}条事件日期无效", code="invalid_events", status=422) from exc
                    elif not (has_unknown_date and date_meta["raw"] == date_value):
                        raise AgriError(f"第{index + 1}条事件日期不完整，须保留为未知字段", code="invalid_events", status=422)
            for key, quantity in event.items():
                is_quantity = key in {"amount_mm", "amount_kg_per_mu", "dosage_kg_per_mu",
                                      "water_volume_L_per_mu", "n", "p2o5", "k2o"}
                if is_quantity and quantity is not None:
                    try:
                        finite = not isinstance(quantity, bool) and isinstance(quantity, (int, float)) \
                            and math.isfinite(float(quantity))
                    except (OverflowError, ValueError):
                        finite = False
                    if not finite or quantity < 0 or (key in {"n", "p2o5", "k2o"} and quantity > 100):
                        raise AgriError(f"第{index + 1}条事件数量必须是非负有限数值", code="invalid_events", status=422)
            events.append(event)
        return events

    @staticmethod
    def _move_event_alias(event: dict[str, Any], alias: str, target: str) -> None:
        if alias in event:
            if target in event and event[target] != event[alias]:
                raise AgriError(f"事件字段 {alias} 与 {target} 冲突", code="invalid_events", status=422)
            event.setdefault(target, event[alias])
            del event[alias]


    @staticmethod
    def _record_with_events(record: Any, events: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(record, dict):
            return record
        result = dict(record)
        section_by_category = {
            "fertilization": "fertilization_records",
            "irrigation": "irrigation_records",
            "protection": "plant_protection_records",
        }
        for event in events:
            category = event["category"]
            mapped = {key: value for key, value in event.items() if key in _ONCE_EVENT_FIELDS[category]}
            if isinstance(mapped.get("date"), str) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", mapped["date"]):
                mapped.pop("date")
            if category == "fertilization" and mapped.get("period") == "unknown":
                mapped["period"] = None
            if category == "observation":
                section = result.get("scouting_and_phenology", {})
                if not isinstance(section, dict):
                    raise AgriError("scouting_and_phenology 必须是对象", code="hard_validation", status=422)
                existing = section.get("scouting_records", [])
                if not isinstance(existing, list):
                    raise AgriError("scouting_records 必须是数组", code="hard_validation", status=422)
                signature = json.dumps(mapped, sort_keys=True, ensure_ascii=False, allow_nan=False)
                known = {json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
                         for item in existing if isinstance(item, dict)}
                if signature not in known:
                    section = dict(section)
                    section["scouting_records"] = [*existing, mapped]
                    result["scouting_and_phenology"] = section
                continue
            if category == "fertilization":
                nutrient_fields = ("period", "date", "n", "p2o5", "k2o", "npk_ratio",
                                   "product_name", "product_amount_raw", "amount_basis",
                                   "product_amount_kg_per_mu", "application_method")
                nutrient = {key: event[key] for key in nutrient_fields if key in event}
                if "product_name" not in nutrient and event.get("fertilizer_type"):
                    nutrient["product_name"] = event["fertilizer_type"]
                if "product_amount_raw" not in nutrient and event.get("amount_raw") is not None:
                    nutrient["product_amount_raw"] = str(event["amount_raw"])
                if "amount_basis" not in nutrient:
                    nutrient["amount_basis"] = "unknown"
                if "product_amount_kg_per_mu" not in nutrient and event.get("amount_kg_per_mu") is not None:
                    nutrient["product_amount_kg_per_mu"] = event["amount_kg_per_mu"]
                if any(key in nutrient for key in ("n", "p2o5", "k2o", "npk_ratio", "product_name",
                                                    "product_amount_raw")):
                    nutrient_rows = result.get("fertilizer_nutrients", [])
                    if not isinstance(nutrient_rows, list):
                        raise AgriError("fertilizer_nutrients 必须是数组", code="hard_validation", status=422)
                    signature = json.dumps(nutrient, sort_keys=True, ensure_ascii=False, allow_nan=False)
                    known = {json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
                             for item in nutrient_rows if isinstance(item, dict)}
                    if signature not in known:
                        result["fertilizer_nutrients"] = [*nutrient_rows, nutrient]
            section_name = section_by_category[category]
            existing = result.get(section_name, [])
            if not isinstance(existing, list):
                raise AgriError(f"{section_name} 必须是数组", code="hard_validation", status=422)
            signature = json.dumps(mapped, sort_keys=True, ensure_ascii=False, allow_nan=False)
            known = {json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
                     for item in existing if isinstance(item, dict)}
            if signature not in known:
                result[section_name] = [*existing, mapped]
        return result

    @staticmethod
    def _has_meaningful_value(value: Any) -> bool:
        if isinstance(value, dict):
            ignored = {"id", "created_at", "updated_at", "validation_warnings"}
            return any(AgriService._has_meaningful_value(child)
                       for key, child in value.items() if key not in ignored)
        if isinstance(value, (list, tuple, set)):
            return any(AgriService._has_meaningful_value(item) for item in value)
        if isinstance(value, str):
            return bool(value.strip())
        return value is not None

    def _possible_duplicates(self, uid: str, events: Any, plot_id: str | None = None,
                             season_id: str | None = None) -> list[dict[str, Any]]:
        if not isinstance(events, list):
            return []
        previous = self.store.list_records(uid, plot_id, season_id)
        signatures: dict[str, str] = {}
        for record in previous:
            for event in record.get("events", []):
                if isinstance(event, dict):
                    signatures[self._event_signature(event)] = event.get("id", "")
        duplicates = []
        for event in events:
            if not isinstance(event, dict):
                continue
            signature = self._event_signature(event)
            if signature in signatures:
                duplicates.append({"event_id": event.get("id"), "existing_event_id": signatures[signature],
                                   "category": event.get("category"), "date": event.get("date")})
        return duplicates

    @staticmethod
    def _event_signature(event: dict[str, Any]) -> str:
        value = {key: event.get(key) for key in ("category", "date", "amount_mm", "amount_kg_per_mu", "product_name", "method")}
        value["raw"] = re.sub(r"\s+", "", str(event.get("raw", "")))
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _validated_field_meta(value: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(value, dict):
            raise AgriError("字段状态必须是对象", code="invalid_field_meta", status=422)
        allowed_keys = {"state", "raw", "precision", "source", "reference_date", "value", "basis"}
        allowed_states = {"known", "unknown", "unrecorded", "not_implemented"}
        allowed_precisions = {"day", "month", "range", "relative", "unknown"}
        allowed_sources = {"farmer_reported", "retrieved", "default", "unknown", "derived", "transcript", "manual"}
        validated = {}
        for field, meta in value.items():
            if not isinstance(field, str) or not re.fullmatch(
                    r"[A-Za-z_]\w*(?:\[\d+\])?(?:\.[A-Za-z_]\w*(?:\[\d+\])?)*", field) \
                    or not isinstance(meta, dict):
                raise AgriError("字段状态须以受支持字段路径映射至对象", code="invalid_field_meta", status=422)
            if set(meta) - allowed_keys:
                raise AgriError(f"字段 {field} 包含不支持的状态属性", code="invalid_field_meta", status=422)
            if "state" in meta and (not isinstance(meta["state"], str)
                                     or meta["state"] not in allowed_states):
                raise AgriError(f"字段 {field} 的状态无效", code="invalid_field_meta", status=422)
            if "precision" in meta and (not isinstance(meta["precision"], str)
                                         or meta["precision"] not in allowed_precisions):
                raise AgriError(f"字段 {field} 的精度无效", code="invalid_field_meta", status=422)
            if "basis" in meta and meta["basis"] not in ("per_mu", "total", "unknown"):
                raise AgriError(f"字段 {field} 的数量基准无效", code="invalid_field_meta", status=422)
            if "source" in meta and (not isinstance(meta["source"], str)
                                      or meta["source"] not in allowed_sources):
                raise AgriError(f"字段 {field} 的来源标记无效", code="invalid_field_meta", status=422)
            if any(key in meta and not isinstance(meta[key], str)
                   for key in ("raw", "source", "reference_date")):
                raise AgriError(f"字段 {field} 的原始值或来源格式无效", code="invalid_field_meta", status=422)
            validated[field] = dict(meta)
        return validated

    @staticmethod
    def _warning_rows(record: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            validated = validate_record(record)
            return [{"field": item.get("field_path", ""), "message": item.get("message", "")}
                    for item in soft_warnings(validated)]
        except AgriError:
            return []

    @staticmethod
    def _questions(data: dict[str, Any], field_meta: dict[str, Any], mode: str = "append",
                   context: dict[str, Any] | None = None) -> list[dict[str, str]]:
        return AgriService._all_questions(data, field_meta, mode, context)[:MAX_QUESTIONS_PER_TURN]

    @staticmethod
    def _all_questions(data: dict[str, Any], field_meta: dict[str, Any], mode: str = "append",
                       context: dict[str, Any] | None = None) -> list[dict[str, str]]:
        questions = []
        asked: set[str] = set()

        def ask(field: str, message: str) -> None:
            if field not in asked:
                asked.add(field)
                questions.append({"field": field, "message": message})

        context = context or {}
        record = data.get("record", {})
        basic = record.get("basic_info", {}) if isinstance(record, dict) else {}
        basic = basic if isinstance(basic, dict) else {}
        crop = basic.get("crop_type") or context.get("crop_type")
        if crop == "wheat":
            ask("basic_info.crop_type", "请确认是冬小麦还是春小麦。")
        if mode == "initial":
            required = (
                ("basic_info.crop_type", crop, "请补充当前作物类型。"),
                ("context.plot_name", context.get("__plot_selected") or basic.get("management_zone")
                 or basic.get("field_location"), "请补充或选择地块。"),
                ("basic_info.area_mu", basic.get("area_mu") or context.get("area_mu"), "请补充种植面积。"),
                ("basic_info.variety_name", basic.get("variety_name") or context.get("variety_name"), "请补充作物品种。"),
                ("sowing_info.sowing_date",
                 record.get("sowing_info", {}).get("sowing_date") if isinstance(record.get("sowing_info", {}), dict) else None,
                 "请补充播种日期；不确定时可明确标记未知。"),
                ("context.season_label", context.get("__season_selected"), "请补充或选择本次调查对应的作季。"),
            )
            for field, value, message in required:
                if not value and not (isinstance(field_meta.get(field), dict)
                                      and field_meta[field].get("state") in
                                      ("unknown", "unrecorded", "not_implemented")):
                    ask(field, message)
        else:
            if not crop:
                ask("basic_info.crop_type", "请确认本次农事对应的当前作物。")
            if not context.get("__plot_selected") and not context.get("plot_name"):
                ask("context.plot_name", "请确认本次农事对应的地块。")
            if not context.get("__season_selected"):
                ask("context.season_label", "请确认本次农事对应的作季。")
        events = data.get("events", [])
        if isinstance(events, list):
            def has_value(value: Any) -> bool:
                return value is not None and (not isinstance(value, str) or bool(value.strip()))

            def has_explicit_state(index: int, field: str) -> bool:
                meta = field_meta.get(f"events[{index}].{field}", {})
                return isinstance(meta, dict) and meta.get("state") in (
                    "unknown", "unrecorded", "not_implemented")

            def ask_missing(index: int, field: str, value: Any, message: str) -> None:
                if not has_value(value) and not has_explicit_state(index, field):
                    ask(f"events[{index}].{field}", message)

            for index, event in enumerate(events):
                if not isinstance(event, dict):
                    continue
                category = event.get("category")
                if category == "fertilization":
                    period_meta = field_meta.get(f"events[{index}].period", {})
                    period_is_user_unknown = isinstance(period_meta, dict) \
                        and period_meta.get("state") in ("unknown", "unrecorded", "not_implemented") \
                        and period_meta.get("source") != "unknown"
                    if event.get("period") in (None, "unknown") and not period_is_user_unknown:
                        ask(f"events[{index}].period", "请确认本次是底肥还是追肥；不清楚时可明确保留为未知。")
                    ask_missing(
                        index, "fertilizer_type", event.get("fertilizer_type"),
                        "请确认本次施肥使用的肥料名称或类型；若本次没施肥，请移除该事件；“未实施”表示计划存在但尚未执行，不等于没施肥。")
                    raw_amount = event.get("amount_raw")
                    amount = raw_amount if has_value(raw_amount) else event.get("amount_kg_per_mu")
                    ask_missing(index, "amount_raw", amount, "请补充本次施肥用量及单位；不清楚时可明确标记未知。")
                    if has_value(raw_amount) and event.get("amount_basis", "unknown") == "unknown" \
                            and not has_explicit_state(index, "amount_basis"):
                        ask(f"events[{index}].amount_basis", "请确认施肥用量是每亩用量还是本次总量；不清楚时可明确标记未知。")
                elif category == "irrigation":
                    ask_missing(index, "operation_type", event.get("operation_type"),
                                "请补充本次灌溉操作类型；不清楚时可明确标记未知。")
                    raw_amount = event.get("amount_raw")
                    ask_missing(index, "amount_raw", raw_amount if has_value(raw_amount) else event.get("amount_mm"),
                                "请补充灌溉水量及单位；不清楚时可明确标记未知。")
                    if has_value(raw_amount) and event.get("amount_basis", "unknown") == "unknown" \
                            and not has_explicit_state(index, "amount_basis"):
                        ask(f"events[{index}].amount_basis", "请确认灌溉水量是每亩用量还是本次总量；不清楚时可明确标记未知。")
                elif category == "protection":
                    ask_missing(index, "target", event.get("target"),
                                "请补充本次植保的防治对象；不清楚时可明确标记未知。")
                    ask_missing(index, "pesticide_name", event.get("pesticide_name"),
                                "请补充本次使用的农药或植保产品名称；不清楚时可明确标记未知。")
                    dosage = event.get("dosage") if has_value(event.get("dosage")) else event.get("dosage_kg_per_mu")
                    ask_missing(index, "dosage", dosage,
                                "请补充本次植保用药剂量及单位；不清楚时可明确标记未知。")
                elif category == "observation":
                    ask_missing(index, "growth_stage_or_leaf_age", event.get("growth_stage_or_leaf_age"),
                                "请补充本次观察对应的生育期或叶龄；不清楚时可明确标记未知。")
                    ask_missing(index, "observation_notes", event.get("observation_notes"),
                                "请补充田间观察内容；不清楚时可明确标记未知。")
                if not event.get("date"):
                    meta = field_meta.get(f"events[{index}].date", {})
                    if not (isinstance(meta, dict) and meta.get("state") == "unknown"
                            and isinstance(meta.get("raw"), str) and meta["raw"].strip()):
                        ask(f"events[{index}].date", "请补充本次操作日期；不确定时可明确标记未知。")
        for field, meta in field_meta.items():
            if isinstance(meta, dict) and meta.get("state") == "unknown" \
                    and meta.get("source") != "manual":
                ask(field, "这项信息尚不明确，方便补充吗？不知道也可以保留未知。")
        return questions

    @staticmethod
    def _draft_response(row: dict[str, Any]) -> DraftResponse:
        keys = ("id", "session_id", "revision", "status", "data", "field_meta", "questions", "errors",
                "warnings", "sources", "plot_id", "season_id", "context", "record_id", "possible_duplicates")
        response = DraftResponse({key: row.get(key) for key in keys if key in row})
        if "context" in response:
            response["context"] = {key: value for key, value in response["context"].items()
                                    if not key.startswith("__")}
        return response

    @staticmethod
    def _now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
