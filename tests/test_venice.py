# not Bend: exercise the installed Python provider interface and Freehand's SSE assembler.
from types import SimpleNamespace
import pytest
from freehand import session, ui, connections
from freehand.runtime import providers as p


def test_venice_route(tmp_path, monkeypatch):
    cfg = session.new_config(tmp_path, interactive=False, overrides={'provider':p.VENICE},
                             settings={'provider':p.CHAT, 'api_base':'https://example.org', 'api_key_env':'OTHER'})
    assert cfg['api_key_env'] == 'VENICE_API_KEY' and not p.Venice.check_route(cfg)
    monkeypatch.setattr(p,'api_key',lambda env: None)
    assert 'VENICE_API_KEY' in session.credentials_problem(cfg)
    assert ui.service_text(cfg) == connections.label(cfg) == 'Venice E2EE (near-v4)'
    monkeypatch.setattr(p.Venice,'models',lambda:['e2ee-fixture'])
    assert ui._fetch_models(cfg) == ['e2ee-fixture']
    for dst in p.PROVIDERS:
        if dst != p.VENICE:
            assert p.convert([],p.VENICE,dst) is None
    for field in ('api_base','api_key_env','auth','request_extra','accounts','gateway'):
        with pytest.raises(p.HTTPStatusError):
            p.Venice().send(SimpleNamespace(cfg={**cfg,field:'other'}),'synthetic','api_key')


def test_venice_tool(monkeypatch):
    events=[]
    agent=SimpleNamespace(cfg={'model':'e2ee-test'},prompt='sys',items=[],tools=[],_on_stream=lambda *e:events.append(e))
    prov=p.get(p.VENICE)
    with pytest.raises(p.HTTPStatusError):
        prov.send(agent,None,'none')
    def fail(payload,agent):
        raise RuntimeError('verification failed')
    monkeypatch.setattr(prov,'invoke',fail)
    with pytest.raises(p.HTTPStatusError):
        prov.send(agent,'synthetic','api_key')
    assert not events
    def reply(payload,agent):
        assert payload['body']['messages'][0]['content']=='sys'
        return (b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c","type":"function",'
                b'"function":{"name":"bash","arguments":"{}"}}]},"finish_reason":"tool_calls"}]}\n\n'
                b'data: {"choices":[],"usage":{"completion_tokens":7}}\n\ndata: [DONE]\n\n')
    monkeypatch.setattr(prov,'invoke',reply)
    result=prov.send(agent,'synthetic','api_key')
    assert result['output']['tool_calls'][0]['function']['name']=='bash'
    assert result['usage']['output_tokens']==7 and events


def test_venice_tool_environment(tmp_path, monkeypatch):
    from freehand.runtime import agent
    a = agent.Agent(tmp_path)
    a.cfg.update(workdir=str(tmp_path), provider=p.VENICE)
    monkeypatch.setenv('VENICE_API_KEY', 'synthetic')
    def inspect(*args, **kwargs):
        assert 'VENICE_API_KEY' not in kwargs['env']
        raise InterruptedError('checked')
    monkeypatch.setattr(agent._osutil, 'popen', inspect)
    with pytest.raises(InterruptedError, match='checked'):
        a.tool_bash({'command':'true'}, 1)
