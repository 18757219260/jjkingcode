"""Capture a trusted local snapshot with --capture FILE before editing the prompts.
Use --baseline FILE after editing to compare tool contracts, character counts and
synthetic histories offline. Adding --live sends the sanitized system and tools
plus synthetic tasks to DeepSeek (12 paid calls). No generated tools are run.
The short, non-thinking probes check specific answers, not full Agent quality.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time

MODEL = 'deepseek-flash'
ROOT = Path(__file__).resolve().parents[1]


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def capture():
    # A fresh home and cwd exclude project instructions, personal skills, memories and Git.
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory() as root:
        previous = Path.cwd()
        original = dict(os.environ)
        try:
            os.chdir(root)
            os.environ.clear()
            os.environ.update(HOME=root, JJKINGCODE_HOME=root, JJKINGCODE_DISABLE_PLUGINS='1', PATH=os.defpath)
            from jjkingcode.web.api import _build_web_system_prompt, initialize_web_tools
            from jjkingcode.core import providers
            from jjkingcode.skill.executor import skill_config
            from jjkingcode.skill.loader import load_skills
            from jjkingcode.tools.registry import compute_active_tools

            initialize_web_tools()
            cfg = {'model': 'deepseek/' + MODEL, '_project_root': root, '_command_surface': 'web',
                   '_web_run_id': 'bench', '_session_id': 'bench', 'memory_enabled': False}
            skills = {s.name: s for s in load_skills(project_root=root)}
            fixtures = {}
            for name in ('default', 'grill-me', 'handoff', 'agri-structed'):
                selected = None if name == 'default' else skills[name]
                effective = skill_config(selected, cfg) if selected else cfg
                tools, _ = compute_active_tools(effective)
                system = _build_web_system_prompt(root, cfg, selected=selected)
                system = system.split('\n# Environment\n')[0] + '\n# Environment\n- Working directory: /workspace'
                system = system.replace(root, '/workspace').replace('JjKingCode, created by the King Wu', 'a local assistant')
                fixtures[name] = {'system': system, 'tools': providers.tools_to_openai(tools)}
            return json.loads(compact(fixtures).replace('jjkingcode_workspace', 'task_workspace').replace('JjKingCode', 'Assistant'))
        finally:
            os.chdir(previous)
            os.environ.clear()
            os.environ.update(original)


def sizes(fixtures):
    return {name: {'tools': len(item['tools']), 'tools_chars': len(compact(item['tools'])),
                   'system_chars': len(item['system'])} for name, item in fixtures.items()}


def compare(before, after):
    def contract(value):
        if isinstance(value, list):
            return [contract(x) for x in value]
        if not isinstance(value, dict):
            return value
        return {k: contract(v) for k, v in value.items() if k != 'description' or not isinstance(v, str)}

    for name in after:
        def tools(version):
            return {tool['function']['name']: contract(tool) for tool in version[name]['tools']}
        if tools(before) != tools(after):
            raise ValueError('Different tool contracts: ' + name)
    def shared_prefix(version):
        pairs = [('default', 'grill-me'), ('grill-me', 'handoff'), ('handoff', 'agri-structed'),
                 ('agri-structed', 'default')]
        return {f'{a}/{b}': {k: len(os.path.commonprefix([compact(version[t][k]) for t in (a, b)]))
                              for k in ('system', 'tools')} for a, b in pairs}

    print(compact({'before': sizes(before), 'after': sizes(after),
                   'common_json_prefix_chars': [shared_prefix(before), shared_prefix(after)]}))


def public_fixture(data):
    text = re.sub('jjkingcode', 'assistant', compact(data), flags=re.I)
    text = re.sub(r"'value':\s*'[^']*'", "'value':'A'", text)
    if any(value in text for value in ('/home/', '/Users/', str(ROOT), 'King Wu')) or re.search(r'\bsk-[A-Za-z0-9_-]{12,}', text):
        raise ValueError('Local data in fixture; refusing upload')
    return json.loads(text)


def context_cases():
    """Fixed synthetic transcripts: same task and evidence, different request history."""
    from jjkingcode.core import agent, compaction, providers
    from jjkingcode.skill.executor import _inline_input
    from jjkingcode.skill.loader import SkillDef, build_skill_prompt

    skill = SkillDef('grill-me', '', [], ['Read'], '逐个核对参数；收到回复后使用最新确认的数值。\n$ARGUMENTS', '/workspace/SKILL.md')
    state = agent.AgentState()
    cfg = {'_web_run_id': 'a', '_interaction_task_prompt': '询问面积'}
    first = build_skill_prompt(skill, '询问面积')
    state.messages = [{'role': 'user', 'content': _inline_input(skill, '询问面积', first, state, cfg)},
                      {'role': 'assistant', 'content': '面积是多少亩？'}]
    reply = '面积为12亩，单价为3元/亩，只回答总金额的数字。'
    full = build_skill_prompt(skill, reply)
    delta = _inline_input(skill, reply, full, state, {**cfg, '_web_run_id': 'b', '_interaction_origin_run': 'a'})
    resume = [[*state.messages, {'role': 'user', 'content': text}] for text in (full, delta)]

    rows = [{'role': 'user', 'content': '查看表格。'}]
    evidence = 'id,value\n' + ''.join(f'{i},{i + 2}\n' for i in range(1600))
    for i in range(7):
        call = {'id': f'call_{i}', 'name': 'Read', 'input': {'file_path': '/workspace/a.csv'}}
        rows.extend([{'role': 'assistant', 'content': '', 'tool_calls': [call]},
                     {'role': 'tool', 'name': 'Read', 'tool_call_id': call['id'], '_tool_status': 'success',
                      'content': evidence if i in (0, 6) else evidence[:60]}])
    rows.append({'role': 'user', 'content': '最后一次读取的结果中，id为1599的value是多少？只回答数字。'})
    state = agent.AgentState(messages=rows)
    state._previous_tools = frozenset(['Read', 'Bash'])
    compaction.maybe_compact(state, {'model': 'deepseek/' + MODEL, 'context_window': 1000000},
                             tool_schemas=[{'name': 'Read'}])
    old_reads = [providers.messages_to_openai(messages) for messages in (rows, state.messages)]
    sizes = {name: [len(compact(h)) for h in versions]
             for name, versions in [('resume', resume), ('old_reads', old_reads)]}
    if any(new >= old for old, new in sizes.values()):
        raise ValueError('Expected both context optimizations to trigger')
    print(compact({'history_chars_before_after': sizes}))
    return resume, old_reads


def scenarios():
    resume, old_reads = context_cases()
    first = [{'role': 'user', 'content': '只回答数字：7+5'}]
    history = [*first, {'role': 'assistant', 'content': '12'}]

    def same(prompt):
        messages = [*history, {'role': 'user', 'content': prompt}]
        return messages, messages

    return [
        ('default', (first, first), '12'),
        ('grill-me', resume, '36'),
        ('grill-me', same('请调用 Read 获取 /workspace/a.csv 前两行。'),
         ('Read', {'file_path': '/workspace/a.csv', 'limit': 2})),
        ('handoff', old_reads, '1601'),
        ('agri-structed', same('仅调用 AgriRead 查询当前待核对草稿。'), ('AgriRead', {'action': 'pending'})),
        ('default', same('只回答数字：第一题的答案是多少？'), '12'),
    ]


def live(before, after, cases):
    from openai import OpenAI
    from dotenv import dotenv_values
    key = os.environ.get('DEEPSEEK_API_KEY') or dotenv_values(Path.home() / '.env', interpolate=False).get('DEEPSEEK_API_KEY')
    if not key:
        raise SystemExit('DEEPSEEK_API_KEY missing; no requests sent')
    import httpx
    with OpenAI(api_key=key, base_url='https://api.deepseek.com', max_retries=0,
                http_client=httpx.Client(timeout=45, follow_redirects=False, trust_env=False)) as client:
        benchmark(client, before, after, cases)


def benchmark(client, before, after, cases):
    from jjkingcode.core.request_metrics import estimate_flash_cny
    totals = [{'tokens': 0, 'passed': 0, 'estimated_cny': 0, 'priced': 0,
               'hit': 0, 'miss': 0, 'output': 0, 'duration_ms': 0} for _ in range(2)]
    prefixes = [secrets.token_hex(8) for _ in range(2)]
    for index, (name, histories, expected) in enumerate(cases):
        for arm in (index % 2, 1 - index % 2):
            history = histories[arm]
            item = (before, after)[arm][name]
            system = {'role': 'system', 'content': prefixes[arm] + '\n' + item['system']}
            start = time.monotonic()
            first, text, usage = None, '', None
            calls = {}
            timestamp = time.time()
            with client.chat.completions.create(model=MODEL, messages=[system, *history], tools=item['tools'],
                    stream=True, stream_options={'include_usage': True}, max_tokens=128,
                    extra_body={'thinking': {'type': 'disabled'}}) as stream:
                for chunk in stream:
                    if chunk.choices:
                        delta = chunk.choices[0].delta
                        if delta.content or delta.tool_calls:
                            first = first or time.monotonic()
                        text += delta.content or ''
                        for fragment in delta.tool_calls or ():
                            call = calls.setdefault(fragment.index, ['', ''])
                            if fragment.function:
                                call[0] += fragment.function.name or ''
                                call[1] += fragment.function.arguments or ''
                    if chunk.usage:
                        usage = chunk.usage
            if not usage:
                raise SystemExit('Missing provider usage; stopping')
            passed = not calls and text.strip() == expected
            if isinstance(expected, tuple) and len(calls) == 1:
                tool, raw = next(iter(calls.values()))
                try:
                    values = json.loads(raw)
                    passed = tool == expected[0] and isinstance(values, dict) and all(
                        values.get(k) == v for k, v in expected[1].items())
                except ValueError:
                    passed = False
            hit = getattr(usage, 'prompt_cache_hit_tokens', None)
            miss = getattr(usage, 'prompt_cache_miss_tokens', None)
            total = totals[arm]
            total['tokens'] += usage.total_tokens
            total['passed'] += int(passed)
            duration = round(1000 * (time.monotonic() - start))
            total['duration_ms'] += duration
            total['output'] += usage.completion_tokens
            if (type(hit) is int and type(miss) is int and min(hit, miss) >= 0
                    and hit + miss == usage.prompt_tokens):
                total['hit'] += hit
                total['miss'] += miss
                total['estimated_cny'] += estimate_flash_cny(hit, miss, usage.completion_tokens, timestamp)
                total['priced'] += 1
            print(compact({'arm': ('before', 'after')[arm], 'index': index, 'mode': name,
                'pass': passed, 'ttft_ms': round(1000 * (first - start)) if first else None,
                'duration_ms': duration, 'tokens': usage.total_tokens,
                'hit': hit, 'miss': miss, 'output': usage.completion_tokens}), flush=True)
    for total in totals:
        if total['priced'] != len(cases):
            total.update(hit=None, miss=None, estimated_cny=None)
        elif total['hit'] + total['miss']:
            total['cache_hit_pct'] = round(100 * total['hit'] / (total['hit'] + total['miss']), 3)
            total['estimated_cny'] = round(total['estimated_cny'], 8)
    print(compact({'before': totals[0], 'after': totals[1]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--capture', type=Path)
    mode.add_argument('--baseline', type=Path)
    parser.add_argument('--live', action='store_true', help='Send 12 paid requests; use only a trusted local baseline')
    args = parser.parse_args()
    if args.live and not args.baseline:
        parser.error('--live requires --baseline')
    current = capture()
    if args.capture:
        with open(args.capture, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(compact(current))
        print(compact(sizes(current)))
        return
    before = json.loads(args.baseline.read_text(encoding='utf-8'))
    compare(before, current)
    before, current = public_fixture(before), public_fixture(current)
    cases = scenarios()
    for _, histories, _ in cases:
        if public_fixture(histories) != list(histories):
            raise ValueError('Non-synthetic content in scenario')
    if args.live:
        try:
            live(before, current, cases)
        except Exception as exc:
            raise SystemExit('Live comparison stopped: ' + type(exc).__name__) from None


if __name__ == '__main__':
    main()
