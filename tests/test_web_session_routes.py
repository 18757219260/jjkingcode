"""Public HTTP parity for folders, batch export/delete and owner boundaries."""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from jjkingcode.web import api
from test_fastapi_web import new_session, register, web_app


def test_folder_crud_move_rename_and_delete_preserve_session_history(web_app):
    client, application, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    chat = api.get_chat_session(sid, user['id'])
    chat._append_msg({'role': 'user', 'content': 'folder history must survive'})
    response = client.post('/api/folders', headers=headers, json={'name': '田间调查'})
    assert response.status_code == 200, response.text
    fid = response.json()['id']
    assert client.post('/api/folders', headers=headers, json={'name': '田间调查'}).status_code == 409
    assert client.patch(f'/api/sessions/{sid}/folder', headers=headers, json={'folder_id': fid}).status_code == 200
    assert client.patch(f'/api/folders/{fid}', headers=headers, json={'name': '本季调查'}).status_code == 200
    assert client.patch(f'/api/sessions/{sid}', headers=headers, json={'title': '东田记录'}).status_code == 200
    sessions = client.get('/api/sessions').json()['sessions']
    assert any(row['id'] == sid and row['title'] == '东田记录' and row['folder_id'] == fid for row in sessions)
    assert any(row['id'] == fid and row['name'] == '本季调查' for row in client.get('/api/folders').json()['folders'])
    visitor = TestClient(application)
    try:
        _, visitor_headers = register(visitor, 'visitor')
        foreign = new_session(visitor, visitor_headers)
        assert visitor.get('/api/folders').json()['folders'] == []
        assert visitor.patch(f'/api/folders/{fid}', headers=visitor_headers, json={'name': 'not owned'}).status_code == 404
        assert visitor.patch(f'/api/sessions/{foreign}/folder', headers=visitor_headers, json={'folder_id': fid}).status_code == 404
        assert visitor.get(f'/api/sessions/{sid}/export').status_code == 404
    finally:
        visitor.close()
    assert client.delete(f'/api/folders/{fid}', headers=headers).json()['ok'] is True
    assert client.get('/api/folders').json()['folders'] == []
    assert next(row for row in client.get('/api/sessions').json()['sessions'] if row['id'] == sid)['folder_id'] is None
    assert client.get(f'/api/sessions/{sid}').json()['messages'][0]['content'] == 'folder history must survive'


def test_batch_export_is_ui_only_and_batch_delete_never_removes_busy_or_foreign_session(web_app, monkeypatch):
    client, application, _ = web_app
    user, headers = register(client)
    first, busy = new_session(client, headers), new_session(client, headers)
    api.get_chat_session(first, user['id'])._append_msg({'role': 'user', 'content': 'short display'},
                                                     model_content='PRIVATE_ATTACHMENT_BODY')
    chat = api.get_chat_session(busy, user['id'])
    entered, release = threading.Event(), threading.Event()

    def blocking(_prompt):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(chat, '_run_agent', blocking)
    visitor = TestClient(application)
    try:
        other_user, other_headers = register(visitor, 'visitor')
        foreign = new_session(visitor, other_headers)
        api.get_chat_session(foreign, other_user['id'])._append_msg({'role': 'user', 'content': 'FOREIGN_PRIVATE_HISTORY'})
        exported = client.post('/api/sessions/batch_export', headers=headers, json={'ids': [first, foreign]})
        assert exported.status_code == 200
        assert exported.headers['content-disposition'].startswith('attachment;')
        assert exported.headers['content-type'].startswith('text/markdown')
        assert 'short display' in exported.text
        assert 'PRIVATE_ATTACHMENT_BODY' not in exported.text and 'FOREIGN_PRIVATE_HISTORY' not in exported.text
        assert client.post('/api/sessions/batch_export', headers=headers, json={'ids': []}).status_code == 400
        assert chat.submit_prompt('controlled offline wait') and entered.wait(2)
        result = client.post('/api/sessions/batch_delete', headers=headers, json={'ids': [first, busy, foreign]})
        assert result.status_code == 200, result.text
        assert result.json()['deleted'] == 1 and set(result.json()['failed']) == {busy, foreign}
        assert client.get(f'/api/sessions/{first}').status_code == 404
        assert client.get(f'/api/sessions/{busy}').status_code == 200
        assert visitor.get(f'/api/sessions/{foreign}').status_code == 200
    finally:
        release.set()
        if chat._agent_thread:
            chat._agent_thread.join(5)
        visitor.close()
