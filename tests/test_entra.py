"""Microsoft Entra ID (`freehand-ai[entra]`): the two Azure services signed by an identity instead of a key. Azure's
library is faked: these tests run without it, and nothing signs in anywhere."""
from __future__ import annotations

import io
import json
import os
import sys
import time
import types

import pytest

from fake_providers import FakeAnthropic, text
from fakes import FakeResponses, load_runtime, make_session, meta, say
from freehand import cli, connections, server, session
from freehand.runtime import auth, providers
from freehand.workbench import WorkbenchError, validate_advanced

SECRET = "sp-secret-never-shown"
TOKEN = "entra-token-never-shown"
OPENAI = "https://contoso-ai.openai.azure.com/openai/v1"
PRINCIPAL = {"identity": "service-principal", "tenant_id": "tenant-1", "client_id": "client-1"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("AZURE_CLIENT_SECRET", "AZURE_OPENAI_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(auth, "entra_installed", lambda: True)
    monkeypatch.setattr(auth, "_entra", {})


def fake_azure(monkeypatch, *tokens, error=None):
    """Azure's libraries as far as Freehand uses them: the four credentials, get_token and the errors. Returns what
    was built, as (class name, arguments)."""
    class AzureError(Exception):
        pass

    class ClientAuthenticationError(AzureError):
        pass

    built: list[tuple] = []
    queue = list(tokens or [TOKEN])

    def credential(name):
        def make(*args, **kwargs):
            built.append((name, args, kwargs))

            def get_token(scope):
                assert scope == "https://ai.azure.com/.default"
                if error:
                    raise {"login": ClientAuthenticationError, "network": AzureError}[error](f"{error} failed")
                return types.SimpleNamespace(token=queue.pop(0) if len(queue) > 1 else queue[0],
                                             expires_on=time.time() + 3600)

            return types.SimpleNamespace(get_token=get_token)
        return make

    identity = types.SimpleNamespace(**{n: credential(n) for n in (
        "DefaultAzureCredential", "AzureCliCredential", "ManagedIdentityCredential", "ClientSecretCredential")})
    exceptions = types.SimpleNamespace(AzureError=AzureError, ClientAuthenticationError=ClientAuthenticationError)
    modules = {"azure": types.ModuleType("azure"), "azure.identity": identity,
               "azure.core": types.ModuleType("azure.core"), "azure.core.exceptions": exceptions}
    modules["azure"].identity, modules["azure"].core = identity, modules["azure.core"]
    modules["azure.core"].exceptions = exceptions
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return built


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())


@pytest.mark.parametrize("options,expected", [
    (None, ("DefaultAzureCredential", (), {})),
    ({"identity": "cli"}, ("AzureCliCredential", (), {})),
    ({"identity": "cli", "tenant_id": "t"}, ("AzureCliCredential", (), {"tenant_id": "t"})),
    ({"identity": "managed"}, ("ManagedIdentityCredential", (), {})),
    ({"identity": "managed", "client_id": "c"}, ("ManagedIdentityCredential", (), {"client_id": "c"})),
    ({"identity": "managed", "object_id": "o"}, ("ManagedIdentityCredential", (),
                                                 {"identity_config": {"object_id": "o"}})),
    ({"identity": "managed", "resource_id": "/r"}, ("ManagedIdentityCredential", (),
                                                    {"identity_config": {"resource_id": "/r"}})),
    (PRINCIPAL, ("ClientSecretCredential", ("tenant-1", "client-1", SECRET), {})),
])
def test_each_identity_is_signed_in_with_its_own_credential(monkeypatch, options, expected):
    built = fake_azure(monkeypatch)
    assert auth.entra_token(options, SECRET) == TOKEN
    assert built == [expected]


@pytest.mark.parametrize("options", [
    {"identity": "nobody"}, {"identity": "cli", "client_id": "c"}, {"identity": "default", "client_id": "c"},
    {"client_id": "c"}, {"identity": "managed", "client_id": "c", "object_id": "o"},
    {"identity": "managed", "tenant_id": "t"}, {"identity": "service-principal", "client_id": "c"},
    {"identity": "service-principal", "tenant_id": "t"}, {**PRINCIPAL, "client_secret": "x"},
    {"identity": "managed", "client_id": ""}, "cli"])
def test_an_identity_that_does_not_add_up_is_refused(monkeypatch, options):
    built = fake_azure(monkeypatch)
    assert auth.entra_options_problem(options)
    with pytest.raises(WorkbenchError):
        validate_advanced({"entra": options})
    if isinstance(options, dict):
        with pytest.raises(auth.NeedLogin):
            auth.entra_token(options, SECRET)
    assert not built


def test_each_identity_has_a_token_of_its_own_and_a_refused_one_is_asked_again(monkeypatch):
    built = fake_azure(monkeypatch, "first", "second", "third", "fourth")
    assert auth.entra_token() == "first" and auth.entra_token() == "first" and len(built) == 1
    assert auth.entra_token({"identity": "cli"}) == "second"
    assert auth.entra_token(force_refresh=True) == "third" and len(built) == 3      # a new credential, not its cache
    assert auth.entra_token(PRINCIPAL, "one") == "fourth"
    assert auth.entra_token(PRINCIPAL, "changed") == "fourth" and len(built) == 5  # a changed secret is another


def test_errors_say_what_to_do(monkeypatch):
    fake_azure(monkeypatch, error="login")
    with pytest.raises(auth.NeedLogin, match="az login.*login failed"):
        auth.entra_token()
    fake_azure(monkeypatch, error="network")
    with pytest.raises(auth.AuthError, match="could not be reached") as raised:
        auth.entra_token({"identity": "cli"})
    assert not isinstance(raised.value, auth.NeedLogin)                              # worth retrying
    with pytest.raises(auth.NeedLogin, match="No client secret"):
        auth.entra_token(PRINCIPAL)
    for name in ("azure", "azure.identity", "azure.core", "azure.core.exceptions"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(auth.NeedLogin, match=r"freehand-ai\[entra\]"):
        auth.entra_token({"identity": "managed"})


@pytest.mark.parametrize("platform,added", [("darwin", True), ("linux", False)])
def test_az_from_homebrew_is_found_by_an_app_opened_from_finder(monkeypatch, platform, added):
    seen = []

    def credential(options, secret):
        def get_token(scope):
            seen.append(os.environ["PATH"].split(os.pathsep))
            return types.SimpleNamespace(token=TOKEN, expires_on=time.time() + 3600)
        return types.SimpleNamespace(get_token=get_token)

    fake_azure(monkeypatch)
    monkeypatch.setattr(auth, "_entra_credential", credential)
    monkeypatch.setattr(auth.sys, "platform", platform)
    monkeypatch.setenv("PATH", "/usr/bin")
    assert auth.entra_token({"identity": "cli"}) == TOKEN
    # last, so nothing already on PATH is shadowed, and gone again before any command runs
    assert seen == [["/usr/bin", *(auth.ENTRA_MAC_PATHS if added else ())]]
    assert os.environ["PATH"] == "/usr/bin"


def test_an_az_planted_in_the_current_folder_is_not_run(monkeypatch):
    built = fake_azure(monkeypatch)
    monkeypatch.setattr(auth, "_local_tool", lambda: ".\\az.cmd")
    with pytest.raises(auth.NeedLogin, match="current folder"):
        auth.entra_token()
    assert not built


@pytest.mark.parametrize("service,provider", [("entra", providers.RESPONSES), ("entra-claude", providers.ANTHROPIC)])
def test_login_sets_up_a_connection_without_any_key(tmp_path, capsys, service, provider):
    assert cli.main(["login", service, "--resource", "contoso-ai", "--deployment", "prod"]) == 0
    assert "Cognitive Services User" in capsys.readouterr().out
    cfg = new_config(tmp_path)
    assert cfg["provider"] == provider and cfg["auth"] == "entra" and cfg["model"] == "prod"
    assert not cfg.get("api_key_env") and not cfg.get("entra") and not auth.Store().api_keys()
    assert session.credentials_problem(cfg) is None
    # the address is the key service's too: how it is signed says which of the two it is
    assert server.Hub.current_service(cfg) == service and connections.label(cfg).endswith("(Entra ID)")
    key = {**cfg, "auth": "api_key", "api_key_env": session.SERVICES[service.replace("entra", "azure")]["api_key_env"]}
    assert server.Hub.current_service(key) == service.replace("entra", "azure")


def test_login_takes_a_user_assigned_identity_by_id_without_asking_anything(tmp_path):
    assert cli.main(["login", "entra", "--resource", "contoso-ai", "--deployment", "prod", "--identity", "managed",
                     "--object-id", "object-1"]) == 0
    assert new_config(tmp_path)["entra"] == {"identity": "managed", "object_id": "object-1"}
    # and a key login afterwards drops it
    sys.stdin, before = io.StringIO("some-key\n"), sys.stdin
    try:
        assert cli.main(["login", "azure", "--default", "--resource", "contoso-ai", "--deployment", "prod"]) == 0
    finally:
        sys.stdin = before
    cfg = new_config(tmp_path)
    assert cfg.get("auth") != "entra" and not cfg.get("entra")


def test_a_service_principals_secret_is_kept_only_where_keys_are(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(SECRET + "\n"))
    assert cli.main(["login", "entra", "--resource", "contoso-ai", "--deployment", "prod", "--identity",
                     "service-principal", "--tenant", "tenant-1", "--client-id", "client-1"]) == 0
    cfg = new_config(tmp_path)
    assert cfg["entra"] == PRINCIPAL and auth.Store().api_keys()[cfg["api_key_env"]] == SECRET
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err + session.settings_path().read_text() + json.dumps(cfg)
    assert connections.label(session.load_settings()) == "Azure OpenAI (Entra ID)"
    assert session.credentials_problem(cfg) is None


def test_identity_options_are_only_for_the_entra_services(capsys):
    assert cli.main(["login", "azure", "--identity", "cli"]) == 2
    assert "are for `freehand login entra`" in capsys.readouterr().err
    assert cli.main(["login", "entra", "--identity", "service-principal"]) == 1
    assert "needs its tenant ID" in capsys.readouterr().err


def test_without_the_extra_login_says_how_to_install_it(monkeypatch, capsys):
    monkeypatch.setattr(auth, "entra_installed", lambda: False)
    assert cli.main(["login", "entra", "--resource", "contoso-ai"]) == 1
    assert "pip install 'freehand-ai[entra]'" in capsys.readouterr().err


def test_the_page_saves_each_kind_of_identity(monkeypatch):
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    assert presets["entra"]["signin"] == "" and presets["entra"]["config"]["auth"] == "entra"
    config = {**presets["entra"]["config"], "model": "prod", "api_base": OPENAI}
    managed = {**config, "entra": {"identity": "managed"}}
    with pytest.raises(WorkbenchError, match="Only a service principal"):
        connections.mutate({"name": "Foundry", "key": SECRET, "default": True, "config": managed})
    assert connections.mutate({"name": "Foundry", "default": True, "config": managed})["ok"]
    saved = session.load_settings()
    assert saved["auth"] == "entra" and saved["entra"] == {"identity": "managed"} and not saved.get("api_key_env")
    assert connections.mutate({"name": "Principal", "key": SECRET, "default": True,
                               "config": {**config, "entra": PRINCIPAL}})["ok"]
    saved = session.load_settings()
    assert auth.Store().api_keys()[saved["api_key_env"]] == SECRET
    assert SECRET not in session.settings_path().read_text()
    assert connections.credential(saved) == {"source": "sign-in", "variable": "", "ready": True, "saved": True}


@pytest.mark.parametrize("address", [
    "http://contoso.openai.azure.com/openai/v1", "https://contoso.openai.azure.com.evil.com/openai/v1",
    "https://evil.com/contoso.openai.azure.com", "https://contoso.openai.azure.com@evil.com/openai/v1",
    "https://evil.com@contoso.openai.azure.com/openai/v1", "https://contoso.openai.azure.com:8443/openai/v1",
    "http://127.0.0.1:4000/v1", "https://api.openai.com/v1", ""])
def test_a_token_is_refused_to_any_other_address(tmp_path, monkeypatch, address):
    built = fake_azure(monkeypatch)
    assert not auth.azure_address(address)
    assert session.credentials_problem({"provider": providers.RESPONSES, "auth": "entra", "api_base": address})
    with pytest.raises(WorkbenchError):
        connections.validate({"provider": providers.RESPONSES, "auth": "entra", "api_base": address or "https://x.io"})
    h = make_session(tmp_path, address, provider=providers.RESPONSES, auth="entra")
    runtime = load_runtime(h)
    agent = runtime.Agent(h)
    agent.load_config()                                    # as a run does before its first call
    with pytest.raises(runtime._auth.NeedLogin, match="only sent to"):
        agent.credentials()
    assert not built


def run_signed(tmp_path, monkeypatch, srv, path, **cfg):
    """A run whose requests go to a local fake, which the address check would otherwise refuse."""
    h = make_session(tmp_path, srv.url + path, auth="entra", pricing_per_token=None, **cfg)
    runtime = load_runtime(h)
    monkeypatch.setattr(runtime._auth, "_entra", {})
    monkeypatch.setattr(runtime._auth, "azure_address", lambda url: True)
    try:
        code = runtime.Agent(h).run()
    finally:
        srv.close()
    return h, code


def written(h):
    return "".join(p.read_text(errors="replace") for p in h.rglob("*") if p.is_file())


def test_azure_openai_gets_the_identitys_token_as_a_bearer(tmp_path, monkeypatch, capsys):
    built = fake_azure(monkeypatch)
    monkeypatch.setenv("AZURE_CLIENT_SECRET", SECRET)
    srv = FakeResponses([[say("signed")]])
    h, code = run_signed(tmp_path, monkeypatch, srv, "/openai/v1", provider=providers.RESPONSES, model="prod-gpt",
                         entra=PRINCIPAL)
    assert code == 0 and meta(h)["finish_summary"] == "signed"
    assert srv.headers[0]["Authorization"] == f"Bearer {TOKEN}"
    assert built == [("ClientSecretCredential", ("tenant-1", "client-1", SECRET), {})]
    captured = capsys.readouterr()
    for hidden in (TOKEN, SECRET):
        assert hidden not in written(h) + captured.out + captured.err


def test_claude_in_foundry_gets_a_bearer_no_x_api_key_and_a_new_token_after_a_401(tmp_path, monkeypatch):
    built = fake_azure(monkeypatch, "old-token", TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")          # the SDK must not add the person's own
    srv = FakeAnthropic([("error", 401, {"error": {"type": "authentication_error", "message": "expired"}}),
                         [text("signed")]])
    h, code = run_signed(tmp_path, monkeypatch, srv, "/anthropic", provider=providers.ANTHROPIC,
                         model="claude-opus-5-5")
    sent = [{k.lower(): v for k, v in headers.items()} for headers in srv.headers]
    assert code == 0 and len(built) == 2
    assert [s["authorization"] for s in sent] == ["Bearer old-token", f"Bearer {TOKEN}"]
    assert not any("x-api-key" in s for s in sent)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_sign_in_names_the_role_that_is_needed(tmp_path, monkeypatch, status):
    fake_azure(monkeypatch)
    refusal = ("error", status, {"error": {"type": "permission_error", "message": "PermissionDenied"}})
    srv = FakeAnthropic([refusal, refusal])
    h, code = run_signed(tmp_path, monkeypatch, srv, "/anthropic", provider=providers.ANTHROPIC,
                         model="claude-opus-5-5")
    said = str(meta(h)["finish_summary"])
    assert code != 0 and "Cognitive Services User" in said and "PermissionDenied" in said


def test_check_lists_no_models_for_a_sign_in_that_could_only_be_refused(monkeypatch, capsys):
    assert cli.main(["login", "entra", "--resource", "contoso-ai", "--deployment", "prod"]) == 0

    def listing(*args, **kwargs):
        raise AssertionError("no model list is asked for")

    monkeypatch.setattr(session, "refresh_models", listing)
    monkeypatch.setattr("freehand.runtime.agent.Agent.run", lambda self: (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        cli.main(["check"])
    assert "model list" not in capsys.readouterr().out
