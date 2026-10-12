from __future__ import annotations

import json
import subprocess
from pathlib import Path


def test_media_processing_consent_cache_and_session_switch(tmp_path):
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
class ChatApp {}
let consent = true;
let prompts = [];
let requests = [];
let nextResponse;
let deferred;
const context = {
  ChatApp, AbortController, Map, Set, console,
  document: {addEventListener() {}},
  window: {confirm(message) { prompts.push(message); return consent; }},
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
function card(id) {
  const button = {disabled: false};
  const status = {textContent: ''};
  return {dataset: {sessionId: id}, isConnected: true, button, status,
    querySelector(selector) {
      return selector === '[data-attachment-status]' ? status : button;
    },
    querySelectorAll() { return [button]; },
  };
}
function app() {
  const value = new ChatApp();
  value.sessionId = 's';
  value.statuses = [];
  value.editors = [];
  value._mediaStatus = (text, error) => value.statuses.push({text, error});
  value._mediaEditor = (attachment, card, text) => value.editors.push({attachment, text});
  value._mediaAttachmentsBySession = new Map([['s', [{id: 'a', filename: 'voice.wav', content_type: 'audio/wav'}]]]);
  value._agriRequest = async (path, options) => {
    requests.push({path, body: JSON.parse(options.body), signal: options.signal});
    if (deferred) return await deferred;
    return nextResponse;
  };
  return value;
}
(async () => {
  let value = app();
  let view = card('s');
  let audio = {id: 'a', content_type: 'audio/wav'};
  nextResponse = {attachment: {...audio, status: 'transcribed_unreviewed', text: '原始识别', metadata: {review_required: true}}};
  consent = false;
  await value._mediaTranscribe(audio, view);
  assert.equal(requests.length, 0);
  assert(prompts[0].includes('阿里'));
  assert.equal(view.button.disabled, false);

  consent = true;
  await value._mediaTranscribe(audio, view);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].body.cloud_consent, true);
  assert.equal(value.editors[0].text, '原始识别');
  assert.equal(value._mediaAttachmentsBySession.get('s')[0].text, '原始识别');
  assert.equal(value._mediaAttachmentsBySession.get('s')[0].status, 'transcribed_unreviewed');
  assert.equal((value._agriPendingAttachmentsBySession?.get('s') || []).length, 0);
  assert(value.statuses.every(item => !item.text.includes('本地转写')));
  assert.equal(view.button.disabled, false);

  prompts = []; requests = [];
  value = app(); view = card('s');
  const document = {id: 'pdf', content_type: 'application/pdf', filename: 'record.pdf'};
  nextResponse = {attachment: {...document, status: 'text_extracted', text: '本地PDF文字'}};
  consent = false;
  await value._mediaProcess(document, view, 'extract');
  assert.equal(prompts.length, 0);
  assert.equal(requests.length, 1);
  assert.notEqual(requests[0].body.cloud_consent, true);
  assert.equal(value.editors[0].text, '本地PDF文字');
  assert.equal(value._mediaAttachmentsBySession.get('s').find(item => item.id === 'pdf').text, '本地PDF文字');

  prompts = []; requests = [];
  const image = {id: 'img', content_type: 'image/png'};
  consent = false;
  await value._mediaProcess(image, view, 'extract');
  assert.equal(requests.length, 0);
  assert(prompts[0].includes('智谱'));
  consent = true;
  nextResponse = {attachment: {...image, status: 'vision_unreviewed', text: '图片待核对文字'}};
  await value._mediaProcess(image, view, 'extract');
  assert.equal(requests[0].body.cloud_consent, true);

  requests = []; value = app(); view = card('s');
  let resolve;
  deferred = new Promise(done => { resolve = done; });
  const pending = value._mediaTranscribe(audio, view);
  const duplicate = value._mediaTranscribe(audio, view);
  assert.equal(requests.length, 1);
  value.sessionId = 'another';
  value._mediaAbortSession('s');
  assert(requests[0].signal.aborted);
  resolve({attachment: {...audio, status: 'transcribed_unreviewed', text: '旧会话结果'}});
  await Promise.all([pending, duplicate]);
  assert.equal(value.editors.length, 0);
  assert.equal(value._mediaAttachmentsBySession.get('s')[0].text, undefined);
  deferred = null;

  requests = []; value = app(); view = card('s');
  value._agriRequest = async () => { throw new Error('云端不可用'); };
  await value._mediaTranscribe(audio, view);
  assert.equal(value.editors.length, 1);
  assert.equal(value.editors[0].text, '');
  assert.equal(view.button.disabled, false);
  assert(value.statuses.some(item => item.error));

  assert.equal(value._mediaStatusText('transcribed_unreviewed'), '转写完成，等待校对');
  assert.equal(value._mediaStatusText('vision_unreviewed'), '图片识别完成，等待校对');
  assert.equal(value._mediaStatusText('processing_failed'), '处理失败，原附件已保留');
})();
"""
    root = Path(__file__).parents[1]
    result = subprocess.run(
        ["node", "-e", script, str(root / "cheetahclaws/web/static/js/media.js")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_settings_show_asr_credentials_independent_of_chat_provider():
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
class ChatApp {}
function node() {
  return {children: [], listeners: {}, textContent: '', value: '',
    append(...children) { this.children.push(...children); },
    appendChild(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
    addEventListener(name, callback) { this.listeners[name] = callback; },
  };
}
const keys = node();
const context = {ChatApp, document: {
  createElement: node,
  getElementById(id) { assert.equal(id, 'sp-api-keys'); return keys; },
}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
(async () => {
  const value = new ChatApp();
  value.sessionId = 's';
  value._selectedProvider = 'zhipu';
  value._settingsConfig = {api_keys_configured: {zhipu: true, dashscope: false}};
  value._renderApiKey();
  assert.equal(keys.children.length, 2);
  const row = keys.children[1];
  assert(row.children.some(item => item.textContent.includes('Qwen')));
  const input = row.children.find(item => item.type === 'password');
  assert(input);
  let saved;
  value.setApiKey = async (provider, key) => { saved = {provider, key}; };
  input.value = 'test-asr-key';
  input.listeners.change();
  assert.equal(saved.provider, 'dashscope');
  assert.equal(saved.key, 'test-asr-key');
  assert.equal(input.value, '');

  value.updateConfig = async (key, secret) => { saved = {key, secret}; return true; };
  value._loadSettings = async () => {};
  await ChatApp.prototype.setApiKey.call(value, 'dashscope', 'test-asr-key');
  assert.equal(saved.key, 'dashscope_api_key');
})();
"""
    root = Path(__file__).parents[1]
    result = subprocess.run(
        ["node", "-e", script, str(root / "cheetahclaws/web/static/js/settings.js")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
