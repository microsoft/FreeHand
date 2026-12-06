"""Claude on Amazon Bedrock signed with an AWS profile or the current AWS login, instead of a Bedrock API key."""
from __future__ import annotations

import io
import json
import sys

import pytest

from fake_providers import FakeAnthropic, text
from fakes import load_runtime, make_session, meta
from freehand import cli, connections, server, session
from freehand.runtime import auth, providers
from freehand.workbench import WorkbenchError

MODEL = "global.anthropic.claude-opus-5-5"


@pytest.fixture(autouse=True)
def aws_home(tmp_path, monkeypatch):
    """AWS files of the test's own (conftest keeps the machine's sign-in out), with a default and a work profile."""
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_BEARER_TOKEN_BEDROCK"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "aws"
    home.mkdir()
    monkeypatch.setenv("AWS_CONFIG_FILE", str(home / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(home / "credentials"))
    (home / "config").write_text("[default]\nregion = us-east-1\n\n[profile work]\nregion = eu-west-1\n\n"
                                 "[sso-session corp]\nsso_region = us-east-1\n")
    monkeypatch.setattr(auth, "_aws", {})
    return home


def credentials_file(home, **profiles):
    (home / "credentials").write_text("".join(
        f"[{name}]\naws_access_key_id = {key}\naws_secret_access_key = secret-{key}\n\n"
        for name, key in profiles.items()))


def login(monkeypatch, *args, typed=""):
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    return cli.main(["login", "bedrock-aws", *args])


def test_login_with_a_profile_points_new_sessions_at_bedrock_in_the_region_and_saves_no_secret(tmp_path, monkeypatch,
                                                                                               capsys):
    assert login(monkeypatch, "--region", "eu-west-1", "--aws-profile", "work") == 0
    assert "Amazon Bedrock (AWS sign-in) in eu-west-1 with the AWS profile work" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "anthropic" and cfg["auth"] == "aws" and cfg["aws_profile"] == "work"
    assert cfg["api_base"] == "https://bedrock-runtime.eu-west-1.amazonaws.com" and cfg["model"] == MODEL
    assert auth.Store().api_keys() == {}


def test_login_without_a_profile_uses_the_current_aws_login_and_an_unknown_profile_saves_nothing(monkeypatch,
                                                                                                capsys):
    assert login(monkeypatch, "--aws-profile", "") == 0
    assert "with your current AWS login" in capsys.readouterr().out
    settings = session.read_settings()
    assert settings["auth"] == "aws" and "aws_profile" not in settings
    assert settings["api_base"] == "https://bedrock-runtime.us-east-1.amazonaws.com"

    assert login(monkeypatch, "--aws-profile", "nope") == 1
    assert "no AWS profile named 'nope'" in capsys.readouterr().err
    assert "aws_profile" not in session.read_settings()


def test_a_profile_in_the_credentials_file_alone_counts_and_boto3_missing_is_said_plainly(aws_home, monkeypatch):
    (aws_home / "config").unlink()
    assert "No AWS sign-in was found" in auth.aws_problem()
    monkeypatch.setenv("AWS_PROFILE", "from-sso")
    assert auth.aws_problem() is None
    monkeypatch.delenv("AWS_PROFILE")
    (aws_home / "config").write_text("[default]\nregion = us-east-1\n\n[profile work]\nregion = eu-west-1\n")
    credentials_file(aws_home, ci="AKIDCI")
    assert auth.aws_profiles() == {"default", "work", "ci"}
    assert auth.aws_problem("ci") is None and auth.aws_problem() is None
    monkeypatch.setattr(auth, "aws_installed", lambda: False)
    assert auth.aws_problem("ci") == auth.AWS_INSTALL
    assert session.credentials_problem({"provider": "anthropic", "auth": "aws"}) == auth.AWS_INSTALL


def test_no_credentials_or_an_unknown_profile_asks_for_an_aws_sign_in(aws_home):
    with pytest.raises(auth.NeedLogin, match=r"aws sso login --profile gone"):
        auth.aws_credentials("gone")
    with pytest.raises(auth.NeedLogin, match=r"No AWS credentials were found\. Run `aws sso login`"):
        auth.aws_credentials()
    assert auth._aws == {}                                       # read again once the person signs in
    credentials_file(aws_home, default="AKIDDEFAULT", work="AKIDWORK")
    assert auth.aws_credentials()[0] == "AKIDDEFAULT" and auth.aws_credentials("work")[0] == "AKIDWORK"
    assert "AKID" not in repr(auth.aws_credentials("work"))


def run_on_fake_bedrock(tmp_path, script, **cfg):
    srv = FakeAnthropic(script, bedrock=True)
    try:
        h = make_session(tmp_path, srv.url, provider="anthropic", auth="aws", model=MODEL, pricing_per_token=None,
                         **cfg)
        code = load_runtime(h).Agent(h).run()
    finally:
        srv.close()
    return srv, h, code


def test_claude_on_bedrock_is_signed_with_the_profile_even_with_a_bedrock_key_in_the_environment(aws_home, tmp_path,
                                                                                                monkeypatch):
    credentials_file(aws_home, default="AKIDDEFAULT", work="AKIDWORK")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "a-key-that-must-not-be-sent")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")                # a test double's address names no region
    srv, h, code = run_on_fake_bedrock(tmp_path, [[text("signed ok")]], aws_profile="work")
    assert code == 0 and meta(h)["finish_summary"] == "signed ok" and meta(h)["auth"] == "aws"
    assert srv.paths[0] == f"/model/{MODEL}/invoke-with-response-stream"
    signature = srv.headers[0]["authorization"]
    assert signature.startswith("AWS4-HMAC-SHA256 Credential=AKIDWORK/")
    assert "/eu-west-1/bedrock/aws4_request" in signature and "x-amz-date" in srv.headers[0]
    assert "x-api-key" not in srv.headers[0] and "a-key-that-must-not-be-sent" not in json.dumps(srv.headers[0])
    assert "model" not in srv.requests[0] and srv.requests[0]["anthropic_version"] == "bedrock-2023-05-31"


def test_a_refused_signature_reads_the_aws_sign_in_again_once(aws_home, tmp_path):
    credentials_file(aws_home, default="AKIDOLD")

    def expired(body):                       # meanwhile the person ran `aws sso login`, which renewed the keys
        credentials_file(aws_home, default="AKIDNEW")
        return ("error", 403, {"message": "The security token included in the request is expired"})
    srv, h, code = run_on_fake_bedrock(tmp_path, [expired, [text("renewed")]])
    assert code == 0 and meta(h)["finish_summary"] == "renewed"
    assert [h["authorization"].split("/")[0] for h in srv.headers] == [
        "AWS4-HMAC-SHA256 Credential=AKIDOLD", "AWS4-HMAC-SHA256 Credential=AKIDNEW"]


@pytest.mark.parametrize("host, region", [
    ("bedrock-runtime.eu-central-1.amazonaws.com", "eu-central-1"),
    ("bedrock-runtime-fips.us-gov-west-1.amazonaws.com", "us-gov-west-1"),
    ("vpce-0abc.bedrock-runtime.ap-southeast-2.vpce.amazonaws.com", "ap-southeast-2"),
    ("evil-bedrock-runtime.us-east-1.amazonaws.com", None), ("127.0.0.1", None)])
def test_the_signing_region_comes_from_the_bedrock_address(host, region):
    found = providers.BEDROCK_REGION.search(host)
    assert (found[1] if found else None) == region


def test_the_page_offers_the_aws_sign_in_and_keeps_each_profile_a_connection_of_its_own(aws_home):
    preset = {p["id"]: p for p in connections.overview()["presets"]}["bedrock-aws"]
    assert preset["config"]["auth"] == "aws" and preset["signin"] == ""
    assert preset["config"]["api_base"] == "https://bedrock-runtime.us-east-1.amazonaws.com"
    config = {**preset["config"], "api_base": "https://bedrock-runtime.eu-west-1.amazonaws.com"}
    assert connections.label(config) == "Amazon Bedrock (AWS sign-in)"
    assert server.Hub.current_service(config) == "bedrock-aws"
    assert connections.identity(config) != connections.identity({**config, "aws_profile": "work"})
    for cid, profile in (("one", None), ("two", "work")):
        assert connections.mutate({"id": None, "name": f"Bedrock {cid}", "default": True,
                                   "config": {**config, "aws_profile": profile}})["ok"]
    items = connections.overview()["items"]
    mine = [p for p in items if p["config"].get("auth") == "aws"]
    assert sorted(p["config"].get("aws_profile") or "" for p in mine) == ["", "work"]
    assert all(p["credential"] == {"source": "sign-in", "variable": "", "ready": True, "saved": False} for p in mine)
    assert all("api_key_env" not in p["config"] for p in mine) and auth.Store().api_keys() == {}
    assert session.read_settings()["aws_profile"] == "work"


@pytest.mark.parametrize("config, problem", [
    ({"provider": "anthropic", "auth": "aws", "api_base": "https://api.anthropic.com"}, "Claude on Bedrock"),
    ({"provider": "openai-chat", "auth": "aws",
      "api_base": "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"}, "Claude on Bedrock"),
    ({"provider": "anthropic", "auth": "aws", "aws_profile": "bad profile",
      "api_base": "https://bedrock-runtime.us-east-1.amazonaws.com"}, "AWS profile name"),
    ({"provider": "anthropic", "auth": "api_key", "aws_profile": "work",
      "api_base": "https://bedrock-runtime.us-east-1.amazonaws.com"}, "only by the AWS sign-in")])
def test_the_aws_sign_in_is_refused_anywhere_but_claude_on_bedrock(config, problem):
    with pytest.raises(WorkbenchError, match=problem):
        connections.validate(config)


def test_the_terminal_login_asks_for_the_region_and_profile_and_refuses_one_not_in_the_files(monkeypatch):
    from types import SimpleNamespace
    from freehand import ui
    said: list[str] = []
    typed = iter(["work", "nope"])
    me = SimpleNamespace(ask_places=lambda service, label: {"region": "eu-west-1"},
                         ask=lambda title, subtitle="", default="": next(typed), say=lambda t, s="": said.append(t))
    ui.Interactive.login_aws(me, "bedrock-aws")
    assert said[-1].startswith("New sessions use Amazon Bedrock (AWS sign-in) in eu-west-1 with the AWS profile work")
    settings = session.read_settings()
    assert settings["auth"] == "aws" and settings["aws_profile"] == "work"
    ui.Interactive.login_aws(me, "bedrock-aws")
    assert "no AWS profile named 'nope'" in said[-1] and session.read_settings()["aws_profile"] == "work"
