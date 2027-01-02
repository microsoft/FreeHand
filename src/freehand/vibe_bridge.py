# not Bend: decode official Vibe ACP events and invoke the generated correlation and grant gates.
"""Stock Vibe and opt-in client-only sessions. Bind the permission dialect before the first prompt."""
from __future__ import annotations

import asyncio

from freehand import acp_binding, acp_bridge as acp, acp_vibe as policy
from freehand.runtime import vibe

CLIENT_ONLY = "dev.freehand/client-only-v1"


class Tools(acp.FreehandMCPServer):
    scoped = True
    version = None
    direct = False

    def begin_turn(self, session_id):
        super().begin_turn(session_id)
        self.events = {}

    def finish_turn(self, ended):
        self.events = {}
        return super().finish_turn(ended)

    def observe(self, event):
        cid = event.get('toolCallId')
        kind = event.get('sessionUpdate')
        if not self._session or not isinstance(cid, str) or not cid or kind not in ('tool_call', 'tool_call_update'):
            return
        if kind == 'tool_call_update' and event.get('status') in ('completed', 'failed', 'cancelled'):
            self.terminal.add(cid)
        # A duplicate start, an update before dispatch or a terminal event invalidates the ID.
        if cid in self.events or kind != 'tool_call' or event.get('status') not in ('pending', 'in_progress'):
            self.events[cid] = None
            with self._lock:
                self._grants.pop(cid, None)
            return
        meta, args = event.get('_meta'), event.get('rawInput')
        name = meta.get('tool_name') if isinstance(meta, dict) and meta.get('effect_kind') == 'tool' else None
        self.events[cid] = (name, args) if isinstance(name, str) and isinstance(args, dict) else None

    def grant(self, params):
        call = params.get('toolCall')
        cid = call.get('toolCallId') if isinstance(call, dict) else None
        if not self._session or not self.version or not isinstance(cid, str):
            return None
        event = self.events.get(cid)
        name, args = event or ('', {})
        tool = name.removeprefix('mcp_freehand.')
        bound = params.get('sessionId') == self._session
        host = name == 'mcp_freehand.' + tool and tool in self.tool_specs
        if bound and event:
            # Even a conflicting request consumes the observation. Do not let a second one repair it.
            self.events[cid] = None
        meta = call.get('_meta')
        full = (set(call) == {'toolCallId', '_meta', 'kind', 'title', 'rawInput'}
                and call.get('kind') == 'other' and isinstance(call.get('title'), str))
        route = isinstance(meta, dict) and meta.get('effect_kind') == 'tool' and meta.get('tool_name') == name
        try:
            same = acp._canonical(call.get('rawInput')) == acp._canonical(args)
        except ValueError:
            return None
        exact = policy.details(self.version == '3.2.9', set(call) == {'toolCallId'}, full, route, same)
        if not acp_binding.correlate(bound, bool(event), host, exact):
            return None
        options = params.get('options')
        if not isinstance(options, list) or not all(isinstance(o, dict) for o in options):
            return None
        # Vibe acts on optionId, not the displayed kind. The shared gate checks uniqueness.
        choices = [(o.get('kind'), o.get('optionId')) for o in options]
        once = ('allow_once', 'allow_once') in choices
        temporary = all(k == v and k in ('allow_once', 'reject_once') for k, v in choices)
        if not policy.options(self.direct, once, temporary):
            return None
        return super().grant({**params, 'tool': tool, 'arguments': args})


def _field(obj, key):
    return obj.get(key) if isinstance(obj, dict) else None


class Client(acp.ACPClient):
    label = 'Mistral Vibe'

    async def open_session(self, params, request, mcp):
        direct = vibe.client_only()
        hello = await self.initialize({'_meta': {CLIENT_ONLY: True}} if direct else {})
        version = _field(_field(hello, 'agentInfo'), 'version')
        caps = _field(_field(hello, 'agentCapabilities'), 'sessionCapabilities')
        echoed = _field(_field(caps, '_meta'), CLIENT_ONLY) is True
        protocol = _field(hello, 'protocolVersion')
        if type(protocol) is not int or protocol != 1 or not policy.negotiate(
                direct, echoed, version == '3.2.9', version == '3.2.10'):
            raise acp.Problem('Incompatible Vibe ACP version or client-only capability. '
                              'Check FREEHAND_VIBE_BIN and VIBE_ACP_CLIENT_ONLY.', status=422)

        prompt = request.get('prompt') or ''
        limit = policy.limit(direct)
        # Retire the old prompt before the program (stock) or direct MCP deadline, not the command.
        self.handoff_budget = limit - 10
        contract = None
        if direct:
            names = [spec['name'] for spec in request.get('tools') or []]
            valid_prompt = isinstance(prompt, str) and bool(prompt.strip())
            if not policy.catalogue(valid_prompt, names == ['bash'], names == ['bash', 'request_user_input']):
                raise acp.Problem('Client-only Vibe requires a Freehand prompt and tool list.', status=422)
            contract = {'server': 'freehand', 'tools': names, 'toolTimeoutSec': limit}
            params['_meta'] = {CLIENT_ONLY: {**contract, 'systemPrompt': prompt}}
        elif request.get('operation') != 'models':
            self.prefix = ('Use only Freehand MCP tools. In run_typescript use async function main() { '
                           'return await tools.mcp_freehand.<name>(args); } Never use native tools. '
                           'Available Freehand names: ' + ', '.join(sorted(self.allowed_tools)) + '.\n' + prompt)

        sess = await self.request('session/new', params, timeout=45.0)
        meta = _field(sess, '_meta')
        present = isinstance(meta, dict) and CLIENT_ONLY in meta
        received = _field(meta, CLIENT_ONLY)
        exact = (isinstance(received, dict) and type(received.get('toolTimeoutSec')) is int
                 and received == contract)
        if not policy.receipt(direct, present, exact):
            raise acp.Problem('Vibe client-only receipt missing or different; no turn sent.', status=422)
        mcp.version, mcp.direct = version, direct
        return sess

    def error(self, err):
        message = str(err.get('message') or '').lower()
        if err.get('code') == -32000 or 'authentication required' in message or 'unauthorized' in message:
            status = 401
            return status, 'Sign in to Mistral Vibe with `vibe-acp --setup`, then retry.'
        status = 429 if 'quota' in message or 'rate limit' in message else 400
        return status, 'Mistral Vibe ACP rejected the request. Check the Vibe CLI and selected model.'

    def models(self, sess):
        rows = acp._controls(sess).get('model', {}).get('options', [])
        return [{'slug': row['value'], 'efforts': ['none' if v == 'off' else v for v in
                 (row.get('_meta') or {}).get('thinking_levels', [])]} for row in rows if row.get('value')]

    async def configure(self, sess, request):
        controls = acp._controls(sess)
        if controls.get('mode', {}).get('currentValue') != 'ask':
            raise acp.Problem('Mistral Vibe must use ask mode.', status=422)
        self.expected['mode'] = 'ask'
        model = request.get('model')
        if model in ('auto', None, ''):
            model = controls.get('model', {}).get('currentValue')
        effort = request.get('effort')
        for key, value in [('model', model), ('thinking', 'off' if effort == 'none' else effort)]:
            option = controls.get(key, {})
            if key == 'thinking' and (not value or not option.get('options')):
                continue
            choices = [row['value'] for row in option.get('options', [])]
            action = acp.turn.plan(True, bool(value) and value in choices, option.get('currentValue') == value)
            if action == 2:
                message = f'Unsupported Vibe {key}; check `freehand models --provider mistral-vibe`.'
                raise acp.Problem(message, status=422)
            if value != option.get('currentValue'):
                result = await self.request('session/set_config_option', {
                    'sessionId': self.session_id, 'configId': key, 'value': value,
                }, timeout=30)
                controls = acp._controls(result)
            self.expected[key] = value
            acp._readback(controls, self.expected)
        return model


if __name__ == '__main__':
    asyncio.run(acp.main((vibe.find_cli, vibe.INSTALL, Client, Tools)))
