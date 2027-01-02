# not Bend: drive the Python bridge, its stdio process, and generated gate with recorded ACP event shapes.
import asyncio
import json
from pathlib import Path
import sys
import os

import pytest

from acp_cases import STOPS, check_turn
from freehand import acp_binding, acp_bridge, cli, connections, session, ui, vibe_bridge
from freehand.runtime import agent, providers, vibe


ARGS = {'command': 'printf TEST', 'background': True}
EVENT = {'sessionUpdate': 'tool_call', 'status': 'in_progress', 'toolCallId': 'c',
         '_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_freehand.bash'}, 'rawInput': ARGS}
KEY = 'dev.freehand/client-only-v1'
ONCE = {'kind': 'allow_once', 'optionId': 'allow_once'}
DENY = {'kind': 'reject_once', 'optionId': 'reject_once'}
ALWAYS = {'kind': 'allow_always', 'optionId': 'allow_always'}
FULL = {'toolCallId': 'c', 'kind': 'other', 'title': 'Run bash', '_meta': EVENT['_meta'], 'rawInput': ARGS}
RICH = {'sessionId': 's', 'toolCall': FULL, 'options': [ONCE, DENY]}
CONTRACT = {'server': 'freehand', 'tools': ['bash'], 'toolTimeoutSec': 600}
PERM = {'sessionId': 's', 'toolCall': {'toolCallId': 'c'},
        'options': [ONCE, ALWAYS]}


@pytest.fixture(autouse=True)
def default_profile(monkeypatch):
    monkeypatch.delenv("VIBE_ACP_CLIENT_ONLY", raising=False)


@pytest.fixture
def tools():
    loop = asyncio.new_event_loop()
    t = vibe_bridge.Tools(loop, [{'name': 'bash', 'parameters': {'properties': {
        'command': {'type': 'string'}, 'background': {'type': 'boolean'}}}}])
    t.version = "3.2.9"
    t.begin_turn('s')
    t.scope = t.new_scope()
    yield t
    t.close()
    loop.close()


def test_generated_binding():
    rows = json.loads((Path(__file__).parents[1] / 'policy/acp/cases.json').read_text())
    assert len({(r['fn'], tuple(r['args'])) for r in rows}) == 44
    turn = json.loads((Path(__file__).parents[1] / 'policy/acp/turn/cases.json').read_text())
    assert len(turn) == 23
    for case in turn:
        assert acp_bridge.turn.FUNCTIONS[case['fn']](*case['args']) == case['expected']
    for row in rows:
        assert acp_binding.FUNCTIONS[row['fn']](*row['args']) is row['expected']


def test_vibe_permission_uses_the_preceding_event(tools):
    client = vibe_bridge.Client("", "", {"bash"}, tools.loop)
    client.mcp = tools
    client.observe(EVENT)
    assert client.decide_permission(PERM) == {"outcome": {"outcome": "selected", "optionId": "allow_once"}}
    assert client.decide_permission(PERM) == {"outcome": {"outcome": "cancelled"}}


def test_exact_once(tools):
    assert not tools.grant(PERM)
    tools.observe(EVENT)
    assert not tools.grant({**PERM, 'sessionId': 'wrong'})
    assert tools.grant(PERM) == 'allow_once'
    assert not tools.grant(PERM)
    assert not tools.enqueue(1, 'bash', {**ARGS, 'background': False}, tools.scope)
    f = tools.enqueue(1, 'bash', ARGS, tools.scope)
    assert f and not tools.enqueue(2, 'bash', ARGS, tools.scope)
    f.set_result('ok')
    assert tools.finish_turn(True)
    tools.begin_turn('s')
    tools.observe(EVENT)
    assert not tools.grant(PERM)


@pytest.mark.parametrize('change', [
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'bash'}},
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_other.bash'}},
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_freehand.not_exposed'}},
    {'_meta': {'effect_kind': 'file_system.bash', 'tool_name': 'mcp_freehand.bash'}},
    {'status': 'failed'}, {'rawInput': None}, {'sessionUpdate': 'tool_call_update'}])
def test_never_grant_other_effects(tools, change):
    tools.observe({**EVENT, **change})
    assert not tools.grant(PERM)
    assert not tools.enqueue(1, 'bash', ARGS, tools.scope)


def test_duplicate_and_abort(tools):
    tools.observe(EVENT)
    tools.observe(EVENT)
    assert not tools.grant(PERM)
    tools.abort()
    tools.begin_turn('s')
    tools.observe(EVENT)
    assert not tools.grant({**PERM, 'toolCall': {'toolCallId': 'c', 'rawInput': ARGS}})
    tools.abort()
    assert not tools.grant(PERM)
    tools.begin_turn('s')
    assert not tools.grant(PERM)


def test_terminal_before_delivery(tools):
    tools.observe(EVENT)
    assert tools.grant(PERM)
    tools.observe({**EVENT, 'sessionUpdate': 'tool_call_update', 'status': 'failed'})
    assert not tools.enqueue(1, 'bash', ARGS, tools.scope)


def test_vibe_controls():
    async def run():
        client = vibe_bridge.Client('', '', set(), asyncio.get_running_loop())
        model = {'id': 'model', 'currentValue': 'a',
                 'options': [{'value': 'a', '_meta': {'thinking_levels': ['off', 'low']}}]}
        mode = {'id': 'mode', 'currentValue': 'ask'}
        thinking = {'id': 'thinking', 'currentValue': 'off', 'options': [{'value': 'off'}, {'value': 'low'}]}
        controls = {'configOptions': [mode, model, thinking]}
        assert client.models(controls) == [{'slug': 'a', 'efforts': ['none', 'low']}]
        assert await client.configure(controls, {'model': 'auto', 'effort': 'none'}) == 'a'
        async def ignored(*args, **kwargs):
            return controls
        client.request = ignored
        with pytest.raises(acp_bridge.Problem, match='retain'):
            await client.configure(controls, {'model': 'a', 'effort': 'low'})
        mode['currentValue'] = 'auto-approve'
        with pytest.raises(acp_bridge.Problem, match='ask mode'):
            await client.configure(controls, {'model': 'auto'})
    asyncio.run(run())


@pytest.mark.skipif(os.name == "nt", reason="fixture executable uses a POSIX shebang")
def test_real_bridge_entry(tmp_path, monkeypatch, capsys):
    # Exercise the bridge executable, with no real credentials or network.
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('FREEHAND_HOME', str(tmp_path / 'fh'))
    monkeypatch.setenv('FREEHAND_VIBE_BIN', str(tmp_path / 'vibe-acp'))
    peer = tmp_path / 'vibe-acp'
    peer.write_text(f'#!{sys.executable}\n' + '''# not Bend: test-only stdio responder
import json,sys
for line in sys.stdin:
    msg=json.loads(line)
    assert len(sys.argv) == 1
    value='vibe-local'
    option={'id':'model','options':[{'value':value}]}
    if msg["method"] == "initialize":
        result = {"protocolVersion": 1, "agentInfo": {"version": "3.2.9"}}
    else:
        result = {"sessionId": "s", "configOptions": [option]}
    print(json.dumps({'id':msg['id'],'result':result}),flush=True)
''')
    peer.chmod(0o700)
    assert vibe.models() == ['vibe-local']
    assert cli.login_vibe(False) == 0
    assert 'Mistral Vibe verified' in capsys.readouterr().out


def test_vibe_connection(monkeypatch):
    cfg = {'provider': 'mistral-vibe', 'model': 'auto'}
    assert session.DEFAULT_MODELS[cfg['provider']] == 'auto'
    assert providers.get(cfg['provider']).name == 'mistral-vibe'
    assert connections.label(cfg) == 'Mistral Vibe'
    assert vibe.valid(cfg)
    monkeypatch.setattr(vibe, 'models', lambda: ['local'])
    assert ui._fetch_models(cfg) == ['local']
    for key in ('api_key_env', 'gateway', 'api_base', 'request_extra'):
        assert not vibe.valid({**cfg, key: 'external'})
    monkeypatch.setenv('MISTRAL_API_KEY', 'not-a-key')
    monkeypatch.setenv('FREEHAND_VIBE_BIN', sys.executable)
    assert 'MISTRAL_API_KEY' not in vibe.Bridge().launch()[1]
    assert vibe.Bridge().launch()[1]['VIBE_SESSION_LOGGING__GENERATE_TITLES'] == 'false'
    items = [{'role': 'user', 'content': 'hello'}]
    for name in ('openai-chat', 'anthropic', 'openai-responses'):
        assert providers.convert(providers.convert(items, cfg['provider'], name), name, cfg['provider']) == items


def test_cancel_timeout_forces_fresh_session(monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        c = vibe_bridge.Client('', '', set(), loop)
        c.session_id = 's'
        ctrl = acp_bridge._Control()
        srv = vibe_bridge.Tools(loop, [], ctrl)
        active = loop.create_future()
        monkeypatch.setattr(c, 'start_request', lambda *args: (1, active))
        monkeypatch.setattr(c, 'cancel', lambda: None)
        async def timeout(pending, timeout):
            active.cancel()
            await pending
            raise asyncio.TimeoutError
        monkeypatch.setattr(asyncio, 'wait_for', timeout)
        loop.call_soon(ctrl.interrupted.set)
        try:
            _, result = await acp_bridge.query(c, {'items': [{'role': 'user', 'content': 'a'}]}, srv, 'a', control=ctrl)
            assert result is acp_bridge.INTERRUPTED
            assert acp_bridge.turn.boundary(True, c.edited, False, False) == 1
        finally:
            srv.close()
    asyncio.run(run())


def test_rpc_ids_are_local_to_each_issued_mcp_session(tools):
    tools.observe(EVENT)
    assert tools.grant(PERM)
    assert not tools.enqueue(3, 'bash', ARGS)
    assert not tools.enqueue(3, 'bash', ARGS, 'unknown')
    first = tools.enqueue(3, 'bash', ARGS, tools.scope)
    first.set_result('one')
    tools.observe({**EVENT, 'toolCallId': 'next'})
    assert tools.grant({**PERM, 'toolCall': {'toolCallId': 'next'}})
    assert not tools.enqueue(3, 'bash', ARGS, tools.scope)
    second = tools.enqueue(3, 'bash', ARGS, tools.new_scope())
    second.set_result('two')
    assert tools.finish_turn(True)


@pytest.mark.parametrize("reason", STOPS)
def test_vibe_turn(tmp_path, monkeypatch, reason):
    async def run():
        loop = asyncio.get_running_loop()
        client = vibe_bridge.Client("", str(tmp_path), set(), loop)
        await check_turn(acp_bridge, client, vibe_bridge.Tools(loop, []), reason, monkeypatch)

    asyncio.run(run())


@pytest.mark.parametrize('scenario', ['warm', 'edit', 'append', 'expired', 'late', 'interrupt'])
@pytest.mark.parametrize('direct', [False, True])
def test_vibe_tool_handoff(monkeypatch, scenario, direct):
    """Drive run(), including the replacement session, not just the suffix helper."""
    if direct:
        monkeypatch.setenv('VIBE_ACP_CLIENT_ONLY', '1')
    prompts, results, deliveries, interrupts = [], [], [], []
    original = {'role': 'user', 'content': 'ORIGINAL'}
    edit = {'role': 'user', 'content': 'AMENDED'}
    note = {'role': 'user', 'content': '[harness] note'}
    request = {'model': 'auto', 'items': [original], 'tools': [{'name': 'bash'}], 'transcript_edits': 0}
    request['prompt'] = 'Synthetic instructions'

    async def run():
        control = acp_bridge._Control()
        cancelled = asyncio.Event()

        class LocalTools(vibe_bridge.Tools):
            def start(self):
                pass  # Exercise the same grants and futures without binding an HTTP port.

        class Peer(vibe_bridge.Client):
            async def start(self):
                pass

            async def request(self, method, params, **kwargs):
                if method == 'initialize':
                    caps = {'_meta': {KEY: True}} if direct else {}
                    return {'protocolVersion': 1, 'agentInfo': {'version': '3.2.10' if direct else '3.2.9'},
                            'agentCapabilities': {'sessionCapabilities': caps}}
                assert method == 'session/new'
                meta = {}
                if direct:
                    contract = dict(params['_meta'][KEY])
                    assert contract.pop('systemPrompt') == request['prompt']
                    meta[KEY] = contract
                return {'sessionId': 's', '_meta': meta, 'configOptions': [
                    {'id': 'mode', 'currentValue': 'ask'},
                    {'id': 'model', 'currentValue': 'local', 'options': [{'value': 'local'}]},
                ]}

            def start_request(self, method, params):
                assert method == 'session/prompt'
                prompts.append((self, params['prompt']))
                self.reply = self.loop.create_future()
                if len(prompts) == 1:
                    self.dispatch('c')
                else:
                    self.finish()
                return 1, self.reply

            def dispatch(self, cid):
                self.observe({**EVENT, 'toolCallId': cid})
                perm = RICH if direct else PERM
                call = {**perm['toolCall'], 'toolCallId': cid}
                assert self.mcp.grant({**perm, 'toolCall': call}) == 'allow_once'
                delivery = self.mcp.enqueue(3, 'bash', ARGS, self.mcp.new_scope())
                deliveries.append(delivery)
                delivery.add_done_callback(self.delivered)

            def delivered(self, delivery):
                if not self.reply.done() and not cancelled.is_set():
                    self.finish()

            def finish(self):
                self.updates.put_nowait({'sessionUpdate': 'agent_message_chunk', 'content': {'text': 'answer'}})
                self.reply.set_result({'result': {'stopReason': 'end_turn'}})

            def cancel(self):
                if cancelled.is_set():
                    return
                cancelled.set()
                assert self.mcp is None and not deliveries[0].done()
                if scenario == 'interrupt':
                    self.loop.call_soon(control.interrupted.set)
                self.loop.call_soon(self.reply.set_result, {'result': {'stopReason': 'cancelled'}})

        def emit(**event):
            if 'result' in event:
                results.append(event['result']['output'])
            if 'interrupted' in event:
                interrupts.append(event)

        async def follow():
            if len(results) != 1:
                return None
            items = [original]
            revision = 0
            if scenario in ('edit', 'interrupt'):
                items = [edit]  # No edit counter change: the prefix check alone should suffice.
            elif scenario == 'append':
                items.append(edit)
                revision = 1
            elif scenario == 'expired':
                await asyncio.wait_for(cancelled.wait(), 1)  # Freehand is still executing the command.
            elif scenario == 'late':
                peer = prompts[0][0]
                peer.observe({**EVENT, 'sessionUpdate': 'tool_call_update', 'status': 'failed'})
                peer.dispatch('retry')  # Already queued before the bridge receives the first result.
            result = {'role': 'tool', 'tool_call_id': 'c', 'content': 'ONE_RESULT'}
            return {**request, 'items': [*items, results[0], result, note], 'transcript_edits': revision}

        monkeypatch.setattr(acp_bridge, 'emit', emit)
        monkeypatch.setattr(acp_bridge, 'read', follow)
        if scenario == 'expired':
            monkeypatch.setattr(vibe_bridge.policy, 'limit', lambda direct: 10)
        await asyncio.wait_for(acp_bridge.run(request, control, (lambda: 'local', '', Peer, LocalTools)), 3)

    asyncio.run(run())
    assert results[0]['tool_calls'][0]['id'] == 'c'
    assert all(f.done() for f in deliveries)
    if scenario == 'interrupt':
        assert interrupts == [{'interrupted': True}] and len(prompts) == len(results) == 1
        return
    assert not interrupts and results[1:] == [{'role': 'assistant', 'content': 'answer'}]
    if scenario == 'warm':
        assert len(prompts) == 1
        assert deliveries[0].result() == [{'type': 'text', 'text': 'ONE_RESULT'},
                                          {'type': 'text', 'text': note['content']}]
    else:
        assert all('ONE_RESULT' not in str(f.result()) for f in deliveries)
        assert len(prompts) == 2 and prompts[0][0] is not prompts[1][0]
        replay = ''.join(block['text'] for block in prompts[1][1])
        assert replay.count('AMENDED') == int(scenario in ('edit', 'append'))
        assert replay.count('ORIGINAL') == int(scenario != 'edit')
        assert replay.count('ONE_RESULT') == replay.count('tool_call_id') == replay.count('[harness] note') == 1


def test_provider_carries_revision_to_generated_gate(tmp_path, monkeypatch):
    requests = []

    class Capture:
        def request(self, operation, body, **kwargs):
            requests.append(body)
            return {}

    runner = agent.Agent(tmp_path)
    runner.cfg = {'provider': 'mistral-vibe', 'model': 'auto'}
    runner.provider = providers.get('mistral-vibe')
    runner.provider.bridge = Capture()
    runner.items = [{'role': 'user', 'content': 'first'}]
    runner.provider.send(runner, None, 'call')
    out = {'role': 'assistant', 'content': 'reply'}
    added = {'role': 'user', 'content': 'added'}
    runner.items = [*runner.items, out, added]
    runner.meta['transcript_edits'] += 1
    runner.provider.send(runner, None, 'call')
    before, after = requests
    assert acp_bridge.suffix(before, out, after) == []
    assert acp_bridge.interrupted_suffix(before, after) == []
    monkeypatch.setattr(acp_binding, 'reuse', lambda *args: True)
    assert acp_bridge.suffix(before, out, after) == [added]
    assert acp_bridge.interrupted_suffix(before, after) == [added]


def test_replay_preserves_tool_image_and_id():
    blocks = acp_bridge.prompt_blocks([{'role': 'tool', 'tool_call_id': 'call-1', 'content': [
        {'type': 'text', 'text': 'caption'}, {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,YWJj'}}
    ]}])
    image, = [b for b in blocks if b['type'] == 'image']
    assert image == {'type': 'image', 'data': 'YWJj', 'mimeType': 'image/png'}
    text = ''.join(b['text'] for b in blocks if b['type'] == 'text')
    assert 'call-1' in text and 'caption' in text and 'YWJj' not in text


def test_vibe_binding():
    rows = json.loads((Path(__file__).parents[1] / 'policy/acp/vibe/cases.json').read_text())
    assert len({(r['fn'], tuple(r['args'])) for r in rows}) == 74
    for row in rows:
        result = vibe_bridge.policy.FUNCTIONS[row['fn']](*row['args'])
        assert type(result) is type(row['expected']) and result == row['expected']


def test_flag_is_explicit_and_part_of_process_identity(monkeypatch):
    monkeypatch.setenv('FREEHAND_VIBE_BIN', sys.executable)
    bridge = vibe.Bridge()
    stock = bridge.account_identity()
    assert 'VIBE_ACP_CLIENT_ONLY' not in bridge.launch()[1]
    monkeypatch.setenv('VIBE_ACP_CLIENT_ONLY', '1')
    assert bridge.account_identity() != stock
    assert bridge.launch()[1]['VIBE_ACP_CLIENT_ONLY'] == '1'
    monkeypatch.setenv('VIBE_ACP_CLIENT_ONLY', 'true')
    with pytest.raises(vibe.copilot.CopilotError, match='0 or 1'):
        bridge.launch()


@pytest.mark.parametrize('direct', [True, False])
def test_detailed_grant_and_delivery(tools, direct):
    tools.version, tools.direct = '3.2.10', direct
    tools.observe(EVENT)
    reordered = {**FULL, 'rawInput': dict(reversed(list(ARGS.items())))}
    choices = [DENY, ONCE] if direct else [ALWAYS, ONCE, DENY]
    assert tools.grant({**RICH, 'toolCall': reordered, 'options': choices}) == 'allow_once'
    assert not tools.grant(RICH)
    assert not tools.enqueue(1, 'bash', {**ARGS, 'background': 1}, tools.scope)
    delivery = tools.enqueue(1, 'bash', ARGS, tools.scope)
    assert delivery and not tools.enqueue(2, 'bash', ARGS, tools.scope)
    delivery.set_result('ok')
    assert tools.finish_turn(True)


@pytest.mark.parametrize('change', [
    {'toolCall': {'toolCallId': 'c'}}, {'toolCall': {**FULL, 'extra': 1}},
    {'toolCall': {**FULL, 'kind': 'execute'}}, {'toolCall': {**FULL, 'title': None}},
    {'toolCall': {**FULL, 'rawInput': {**ARGS, 'background': 1}}},
    {'toolCall': {**FULL, 'rawInput': {'command': 'printf OTHER'}}},
    {'toolCall': {**FULL, 'rawInput': {'timeout_s': float('nan')}}},
    {'toolCall': {**FULL, '_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_other.bash'}}},
    {'toolCall': {**FULL, '_meta': {'effect_kind': 'file_system.bash', 'tool_name': 'mcp_freehand.bash'}}},
    {'toolCall': {**FULL, '_meta': None}}, {'options': [ONCE, ALWAYS]}, {'options': [ONCE, ONCE]},
    {'options': [ONCE, None]}, {'options': [DENY]}, {'options': [{**ONCE, 'optionId': 'allow_always'}]},
    {'options': [{**ONCE, 'optionId': 'allow_always_permanent'}, ONCE]},
])
def test_conflicting_request_burns_the_observation(tools, change):
    tools.version, tools.direct = '3.2.10', True
    tools.observe(EVENT)
    assert not tools.grant({**RICH, **change})
    assert not tools.grant(RICH)
    assert not tools.enqueue(1, 'bash', ARGS, tools.scope)


def test_permission_gate_is_wired(tools, monkeypatch):
    tools.version, tools.direct = '3.2.10', True
    tools.observe(EVENT)
    monkeypatch.setattr(vibe_bridge.policy, 'details', lambda *args: False)
    assert not tools.grant(RICH)


@pytest.mark.parametrize('fault', [
    None, 'interactive', 'unadvertised', 'legacy', 'unknown', 'not_bool', 'protocol', 'bad_caps', 'no_receipt',
    'extra_field',
    'extra_tool', 'wrong_source', 'float_timeout', 'short_timeout', 'blank', 'no_tools', 'duplicate', 'different',
    'reject_policy', 'not_ask',
])
def test_client_only_open_before_prompt(fault, monkeypatch):
    monkeypatch.setenv('VIBE_ACP_CLIENT_ONLY', '1')
    contract = {**CONTRACT, 'tools': ['bash', 'request_user_input']} if fault == 'interactive' else CONTRACT
    prompt = '  臺灣\n\n'
    calls = []
    results = []
    if fault == 'reject_policy':
        monkeypatch.setattr(vibe_bridge.policy, 'receipt', lambda *args: False)

    class LocalTools(vibe_bridge.Tools):
        def start(self):
            pass

    class Peer(vibe_bridge.Client):
        async def start(self):
            pass

        async def request(self, method, params, **kwargs):
            calls.append(method)
            if method == 'initialize':
                assert params['clientCapabilities'] == {'_meta': {KEY: True}}
                version = {'legacy': '3.2.9', 'unknown': '3.2.11'}.get(fault, '3.2.10')
                meta = {} if fault == 'unadvertised' else {KEY: 1 if fault == 'not_bool' else True}
                caps = [] if fault == 'bad_caps' else {'_meta': meta}
                return {'protocolVersion': True if fault == 'protocol' else 1, 'agentInfo': {'version': version},
                        'agentCapabilities': {'sessionCapabilities': caps}}
            assert method == 'session/new'
            assert params['_meta'] == {KEY: {**contract, 'systemPrompt': prompt}}
            server, = params['mcpServers']
            assert server['name'] == 'freehand' and server['type'] == 'http'
            change = {'extra_field': {'systemPrompt': prompt}, 'extra_tool': {'tools': ['bash', 'read_file']},
                      'wrong_source': {'server': 'other'}, 'float_timeout': {'toolTimeoutSec': 600.0},
                      'short_timeout': {'toolTimeoutSec': 60}}.get(fault, {})
            meta = {} if fault == 'no_receipt' else {KEY: {**contract, **change}}
            return {'sessionId': 's', '_meta': meta, 'configOptions': [
                {'id': 'mode', 'currentValue': 'auto' if fault == 'not_ask' else 'ask'},
                {'id': 'model', 'currentValue': 'local', 'options': [{'value': 'local'}]},
            ]}

        def start_request(self, method, params):
            calls.append(method)
            assert self.handoff_budget == 590
            assert self.mcp.version == '3.2.10' and self.mcp.direct
            assert params == {'sessionId': 's', 'prompt': [{'type': 'text', 'text': 'hello'}]}
            self.updates.put_nowait({'sessionUpdate': 'agent_message_chunk', 'content': {'text': 'ok'}})
            reply = self.loop.create_future()
            reply.set_result({'result': {'stopReason': 'end_turn'}})
            return 1, reply

    async def eof():
        return None

    monkeypatch.setattr(acp_bridge, 'read', eof)
    monkeypatch.setattr(acp_bridge, 'emit', lambda **event: results.append(event))
    names = {'no_tools': [], 'duplicate': ['bash', 'bash'], 'different': ['read_file']}.get(fault, contract['tools'])
    request = {'model': 'auto', 'prompt': '  ' if fault == 'blank' else prompt,
               'items': [{'role': 'user', 'content': 'hello'}], 'tools': [{'name': name} for name in names]}
    run = acp_bridge.run(request, None, (lambda: 'local', '', Peer, LocalTools))
    if fault in (None, 'interactive'):
        asyncio.run(run)
        assert calls == ['initialize', 'session/new', 'session/prompt']
        assert results[-1]['result']['output']['content'] == 'ok'
    else:
        with pytest.raises(acp_bridge.Problem) as err:
            asyncio.run(run)
        assert err.value.status == 422 and not results
        assert calls == (['initialize'] if fault in {
            'unadvertised', 'legacy', 'unknown', 'not_bool', 'protocol', 'bad_caps', 'blank', 'no_tools',
            'duplicate', 'different',
        } else ['initialize', 'session/new'])
