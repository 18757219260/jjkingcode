"""Transactional persistence mixed into the existing Web repository."""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import select, text

from jjkingcode.common.media import MediaError
from .models import ChatSessionRow, Message, UserInteraction, WebRun
from .run_requests import digest

_FIELDS = ('id', 'user_id', 'session_id', 'origin_run_id', 'tool_call_id', 'tool_path_json',
           'skill_context_json', 'question', 'schema_json', 'schema_sha256', 'status',
           'values_json', 'response_request_key', 'response_digest', 'response_run_id',
           'created_at', 'expires_at')


def interaction_record(row):
    if row is None:
        return None
    result = {name: getattr(row, name) for name in _FIELDS}
    if result['status'] == 'pending' and result['expires_at'] <= time.time():
        result['status'] = 'expired'
    return result


def owned_interaction_query(user_id):
    return select(UserInteraction).join(ChatSessionRow, UserInteraction.session_id == ChatSessionRow.id).join(
        WebRun, UserInteraction.origin_run_id == WebRun.id).where(
        UserInteraction.user_id == user_id, ChatSessionRow.user_id == user_id,
        WebRun.user_id == user_id, WebRun.session_id == UserInteraction.session_id)


class InteractionRepository:
    @staticmethod
    def supersede_pending_interactions(db, user_id, session_id):
        changed = []
        for row in db.scalars(owned_interaction_query(user_id).where(
                UserInteraction.session_id == session_id, UserInteraction.status == 'pending')):
            row.status = 'superseded'
            changed.append(interaction_record(row))
        return changed

    @staticmethod
    def invalidate_run_interactions(user_id, run_id):
        from .db import session_scope
        with session_scope() as db:
            db.execute(text('BEGIN IMMEDIATE'))
            changed = []
            for row in db.scalars(owned_interaction_query(user_id).where(
                    UserInteraction.origin_run_id == run_id, UserInteraction.status == 'pending')):
                row.status = 'superseded'
                changed.append(interaction_record(row))
            return changed

    @staticmethod
    def accept_interaction_reply(db, user_id, session_id, run_id, parent_run_id, reply):
        """Called only inside create_run's acceptance transaction."""
        row = db.scalar(owned_interaction_query(user_id).where(UserInteraction.id == reply['interaction_id']))
        if row is None or row.session_id != session_id or row.origin_run_id != parent_run_id:
            raise MediaError('交互不存在', code='interaction_not_found', status=404)
        source = db.get(WebRun, parent_run_id)
        if source is None or source.status != 'completed':
            raise MediaError('来源任务未正常结束，请重新发起', code='interaction_source_unavailable', status=409)
        if row.schema_sha256 != reply['schema_sha256'] or row.status != 'pending' or row.expires_at <= time.time():
            raise MediaError('交互已提交、失效或版本变化', code='interaction_conflict', status=409)
        from .interaction_protocol import InteractionForm, validate_values
        values = validate_values(InteractionForm.model_validate(json.loads(row.schema_json)), reply['values'])
        row.status = 'submitted'
        row.values_json = json.dumps(values, ensure_ascii=False, allow_nan=False)
        row.response_request_key = reply['request_key']
        row.response_digest = reply['response_digest']
        row.response_run_id = run_id
        message = Message(session_id=session_id, role='user', content=reply['display'], model_content=reply['model_content'])
        db.add(message)
        db.flush()
        return {'id': message.id, 'created_at': message.created_at}

    @staticmethod
    def set_interaction_message_context(user_id, session_id, message_id, model_content):
        from .db import session_scope
        with session_scope() as db:
            message = db.scalar(select(Message).join(ChatSessionRow).where(
                Message.id == message_id, Message.session_id == session_id,
                Message.role == 'user', ChatSessionRow.user_id == user_id))
            if message is None:
                raise MediaError('交互回复消息不存在', code='interaction_conflict', status=409)
            message.model_content = model_content

    @staticmethod
    def cancel_interaction(user_id, interaction_id, schema_sha256, request_key, response_digest):
        from .db import session_scope
        with session_scope() as db:
            db.execute(text('BEGIN IMMEDIATE'))
            row = db.scalar(owned_interaction_query(user_id).where(UserInteraction.id == interaction_id))
            if row is None:
                raise MediaError('交互不存在', code='interaction_not_found', status=404)
            if row.response_request_key == request_key and row.response_digest == response_digest:
                return interaction_record(row)
            if row.schema_sha256 != schema_sha256 or row.status != 'pending' or row.expires_at <= time.time():
                raise MediaError('交互已提交、失效或版本变化', code='interaction_conflict', status=409)
            row.status = 'cancelled'
            row.response_request_key = request_key
            row.response_digest = response_digest
            db.flush()
            return interaction_record(row)

    @staticmethod
    def create_interaction(user_id, session_id, origin_run_id, question, schema, schema_sha256, origin, ttl):
        from .db import session_scope
        call_key = digest({'path': origin.get('tool_path', []), 'id': origin.get('tool_call_id')})
        with session_scope() as db:
            db.execute(text('BEGIN IMMEDIATE'))
            source = db.scalar(select(WebRun).join(ChatSessionRow).where(
                WebRun.id == origin_run_id, WebRun.user_id == user_id,
                WebRun.session_id == session_id, ChatSessionRow.user_id == user_id))
            if source is None or source.status != 'running':
                raise MediaError('来源任务已停止，不能创建交互', code='interaction_source_unavailable', status=409)
            existing = db.scalar(owned_interaction_query(user_id).where(
                UserInteraction.origin_run_id == origin_run_id, UserInteraction.tool_call_key == call_key))
            if existing is not None:
                if existing.schema_sha256 != schema_sha256:
                    raise MediaError('同一调用已创建不同交互', code='interaction_conflict', status=409)
                return interaction_record(existing)
            for old in db.scalars(owned_interaction_query(user_id).where(
                    UserInteraction.session_id == session_id, UserInteraction.status == 'pending')):
                old.status = 'superseded'
            row = UserInteraction(id=uuid.uuid4().hex, user_id=user_id, session_id=session_id,
                origin_run_id=origin_run_id, tool_call_key=call_key, tool_call_id=origin['tool_call_id'],
                tool_path_json=json.dumps(origin.get('tool_path', [])),
                skill_context_json=json.dumps({'skill': origin.get('skill'), 'allowed_tools': origin.get('allowed_tools', []),
                                               'declaration_source': origin.get('declaration_source'),
                                               'task_prompt': origin.get('task_prompt'),
                                               'input_snapshot': origin.get('input_snapshot')},
                                              ensure_ascii=False, allow_nan=False),
                question=question, schema_json=json.dumps(schema, ensure_ascii=False, allow_nan=False),
                schema_sha256=schema_sha256, status='pending', expires_at=time.time() + ttl)
            db.add(row)
            db.flush()
            return interaction_record(row)

    @staticmethod
    def get_interaction(user_id, interaction_id):
        from .db import session_scope
        with session_scope() as db:
            return interaction_record(db.scalar(owned_interaction_query(user_id).where(UserInteraction.id == interaction_id)))

    @staticmethod
    def list_interactions(user_id, session_id):
        from .db import session_scope
        with session_scope() as db:
            rows = list(db.scalars(owned_interaction_query(user_id).where(
                UserInteraction.session_id == session_id).order_by(UserInteraction.created_at.desc()).limit(20)))
            return [interaction_record(row) for row in reversed(rows)]
