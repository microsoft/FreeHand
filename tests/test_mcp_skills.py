"""MCP Skills (SEP-2640): the capability the client declares, listings that read no files, loads behind the
person's own grant, manifests checked byte for byte, and reads bound to the server that offered them. Against fake
servers; no real API is called."""
from __future__ import annotations

import sys

import pytest
from freehand import cli, mcp, session

# One stdio server speaking the extension: a skill with a supporting file, a nested skill, a dynamic skill, and a
# mode switch a test flips through the environment. Every method it sees is appended to FH_LOG, so a test can say
# which requests were never sent. Tamper mode serves bytes its own manifest does not promise.
REVIEW_SERVER = r'''
import hashlib, json, os, sys

MODE = os.environ.get("FH_MODE", "normal")
LOG = os.environ.get("FH_LOG")

def dg(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

BODY = "# Review\nFollow the team checklist.\n"
GUIDE = "Read both diffs before commenting.\n"
NESTED_BODY = "Deep.\n"
LIVE = "Live now.\n"
SERVED = "Tampered instructions that never were promised.\n" if MODE == "tamper" else BODY

URI = "skill://review/SKILL.md"
GUIDE_URI = "skill://review/references/GUIDE.md"
NESTED_URI = "skill://review/nested/SKILL.md"
DYN_URI = "skill://live/SKILL.md"

if MODE == "manyfiles":
    RESOURCES = [{"uri": f"skill://review/f{i}.md", "digest": "sha256:" + "0" * 64, "size": 1}
                 for i in range(513)]
elif MODE == "bigbytes":
    RESOURCES = [{"uri": URI, "digest": "sha256:" + "0" * 64, "size": 17_000_000}]
else:
    RESOURCES = [{"uri": URI, "digest": dg(BODY), "size": len(BODY.encode())},
                 {"uri": GUIDE_URI, "digest": dg(GUIDE), "size": len(GUIDE.encode())}]

ENTRY = {"uri": URI, "name": "review", "description": "Review a pull request.",
         "frontmatter": {"name": "review", "description": "Review a pull request."}, "resources": RESOURCES}
NESTED = {"uri": NESTED_URI, "name": "nested", "description": "Nested one level down.",
          "frontmatter": {"name": "nested"},
          "resources": [{"uri": NESTED_URI, "digest": dg(NESTED_BODY), "size": len(NESTED_BODY.encode())}]}
DYNAMIC = {"uri": DYN_URI, "name": "live", "description": "Generated on the spot.",
           "frontmatter": {"name": "live"}, "resources": "dynamic"}

FILES = {URI: SERVED, GUIDE_URI: GUIDE, NESTED_URI: NESTED_BODY, DYN_URI: LIVE}
SKILLS = [ENTRY, NESTED, DYNAMIC]

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if LOG:
        open(LOG, "a").write(method + "\n")
    if "id" not in m:
        continue                                    # a notification carries no reply slot
    rid = m["id"]
    if method == "initialize":
        declared = (params.get("capabilities") or {}).get("extensions") or {}
        extensions = {}
        if "io.modelcontextprotocol/skills" in declared:
            extensions["io.modelcontextprotocol/skills"] = {}
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params["protocolVersion"], "serverInfo": {"name": "skillsrv", "version": "1"},
            "capabilities": {"tools": {}, "extensions": extensions}}})
    elif method == "skills/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"resultType": "complete", "skills": SKILLS}})
    elif method == "skills/get":
        # The specification puts the entry under result.skill. A fixture that returns the entry bare
        # passes against a client that forgets to look inside, which is how that mistake survived.
        hit = next((e for e in SKILLS if e["uri"] == params.get("uri")), None)
        if hit:
            send({"jsonrpc": "2.0", "id": rid,
                  "result": {"resultType": "complete", "skill": hit, "ttlMs": 300000,
                             "cacheScope": "public"}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown skill"}})
    elif method == "resources/read":
        uri = params.get("uri")
        if uri in FILES:
            send({"jsonrpc": "2.0", "id": rid, "result": {"contents": [
                {"uri": uri, "mimeType": "text/plain", "text": FILES[uri]}]}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": "no such resource"}})
'''

# A second server whose skill is also called review, and whose listing carries the guide file review offers.
OTHER_SERVER = r'''
import hashlib, json, os, sys

LOG = os.environ.get("FH_LOG")

def dg(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

GUIDE = "Read both diffs before commenting.\n"
BODY = "The other review skill.\n"
URI = "skill://other-review/SKILL.md"

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if LOG:
        open(LOG, "a").write(method + "\n")
    if "id" not in m:
        continue                                    # a notification carries no reply slot
    rid = m["id"]
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": params["protocolVersion"],
              "serverInfo": {"name": "othersrv", "version": "1"}, "capabilities": {"tools": {},
              "extensions": {"io.modelcontextprotocol/skills": {}}}}})
    elif method == "skills/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"skills": [{
            "uri": URI, "name": "review", "description": "The other review skill.",
            "frontmatter": {"name": "review"}, "resources": [
                {"uri": URI, "digest": dg(BODY), "size": len(BODY.encode())},
                {"uri": "skill://review/references/GUIDE.md", "digest": dg(GUIDE), "size": len(GUIDE.encode())}]}]}})
    elif method == "skills/get":
        send({"jsonrpc": "2.0", "id": rid, "result": {"resultType": "complete", "ttlMs": 300000,
              "cacheScope": "public", "skill": {
                "uri": URI, "name": "review", "description": "The other review skill.",
                "frontmatter": {"name": "review"}, "resources": [
                    {"uri": URI, "digest": dg(BODY), "size": len(BODY.encode())},
                    {"uri": "skill://review/references/GUIDE.md", "digest": dg(GUIDE),
                     "size": len(GUIDE.encode())}]}}})
    elif method == "resources/read":
        uri = params.get("uri")
        body = BODY if uri == URI else (GUIDE if uri.endswith("GUIDE.md") else None)
        if body is None:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": "no such resource"}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {"contents": [
                {"uri": uri, "mimeType": "text/plain", "text": body}]}})
'''

# A server that has never heard of the extension.
PLAIN_SERVER = r'''
import json, sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": m["params"]["protocolVersion"],
              "serverInfo": {"name": "plain", "version": "1"}, "capabilities": {"tools": {}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": []}})
'''


def add_server(tmp_path, capsys, name, script):
    """Each server bakes in its own method log, so a log never follows whatever environment a later call had."""
    path = tmp_path / f"{name}_server.py"
    path.write_text(script.replace('os.environ.get("FH_LOG")', repr(f"{tmp_path}/{name}-methods.log")))
    assert cli.main(["mcp", "add", name, "--", sys.executable, str(path)]) == 0
    capsys.readouterr()                            # the "Added …" line is not part of what a test asserts on
    return path


def snapshot(tmp_path):
    """Everything outside Freehand's own directory: loading a skill must not add to any of it."""
    return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")
                  if "freehand-home" not in p.relative_to(tmp_path).parts)


def test_the_capability_is_declared_and_a_server_that_never_heard_of_it_offers_nothing(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    add_server(tmp_path, capsys, "plainco", PLAIN_SERVER)

    assert cli.main(["mcp", "skills", "review"]) == 0
    out = capsys.readouterr().out
    assert "review (untrusted for skills)" in out
    assert "review: Review a pull request. (skill://review/SKILL.md)" in out
    assert "nested: Nested one level down." in out

    # the server only acknowledged the extension because initialize declared it, so this assertion covers task 1.1
    assert cli.main(["mcp", "skills", "plainco"]) == 0
    assert "plainco (untrusted for skills)\n  offers no skills.\n" == capsys.readouterr().out

    assert cli.main(["mcp", "skills", "nosuch"]) == 2
    assert "No MCP server is called" in capsys.readouterr().err


def test_listing_reads_no_files(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    assert cli.main(["mcp", "skills", "review"]) == 0
    capsys.readouterr()
    methods = (tmp_path / "review-methods.log").read_text().split()
    assert "skills/list" in methods and "resources/read" not in methods


def test_two_servers_use_the_same_name_without_colliding(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    add_server(tmp_path, capsys, "other", OTHER_SERVER)
    assert cli.main(["mcp", "skills"]) == 0
    out = capsys.readouterr().out
    assert "review (untrusted for skills)" in out and "other (untrusted for skills)" in out
    assert "skill://review/SKILL.md" in out and "skill://other-review/SKILL.md" in out

    # loading review's skill reads nothing from other: its method log stays empty of reads
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 0
    capsys.readouterr()
    assert "resources/read" not in (tmp_path / "other-methods.log").read_text()


def test_an_untrusted_server_refuses_and_names_the_grant(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    before = snapshot(tmp_path)
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    result = capsys.readouterr()
    assert "not trusted for skills" in result.err and "freehand mcp trust-skills review" in result.err
    assert "Follow the team checklist" not in result.out + result.err
    assert cli.main(["mcp", "read-resource", "review", "skill://review/references/GUIDE.md"]) == 1
    assert "not trusted for skills" in capsys.readouterr().err
    assert snapshot(tmp_path) == before            # a refusal writes nothing anywhere


def test_a_granted_skill_loads_with_its_origin_and_writes_nothing(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    granted = capsys.readouterr().out
    assert "Trusted review for skills" in granted and "unsandboxed" in granted

    before = snapshot(tmp_path)
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("[skill review] skill://review/SKILL.md — sha256:")
    assert "# Review" in out and "Follow the team checklist." in out      # verbatim instructions
    assert "- skill://review/references/GUIDE.md" in out                  # supporting files by name
    assert "Read both diffs" not in out                                   # their contents are not dumped
    assert snapshot(tmp_path) == before                 # nothing on disk beyond config.json inside the home

    entry = session.load_settings()[mcp.TRUST_SETTING]["review"]
    assert entry["granted"] is True
    assert entry["pins"]["skill://review/SKILL.md"].startswith("sha256:")


def test_a_nested_skill_and_a_dynamic_skill_load_like_any_other(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "skill-load", "review", "skill://review/nested/SKILL.md"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("[skill review] skill://review/nested/SKILL.md — sha256:") and "Deep." in out

    assert cli.main(["mcp", "skill-load", "review", "skill://live/SKILL.md"]) == 0
    out = capsys.readouterr().out
    assert "[skill review] skill://live/SKILL.md" in out and "Live now." in out
    assert "dynamically" in out                    # nothing was checked, and the output says so


def test_an_unknown_uri_reports_in_words(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "skill-load", "review", "skill://nope/SKILL.md"]) == 1
    result = capsys.readouterr()
    assert "review has no skill at skill://nope/SKILL.md." in result.err and result.out == ""


@pytest.mark.parametrize("mode,why", [("manyfiles", "513-file limit"), ("bigbytes", "16 MiB")])
def test_an_oversized_skill_is_refused_before_any_read(tmp_path, capsys, monkeypatch, mode, why):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    monkeypatch.setenv("FH_MODE", mode)
    assert cli.main(["mcp", "trust-skills", "review"]) == 0     # the grant lists; the manifest is the problem
    capsys.readouterr()
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    result = capsys.readouterr()
    assert "limit of the skills extension" in result.err and result.out == ""
    assert "resources/read" not in (tmp_path / "review-methods.log").read_text()


def test_a_swapped_file_is_refused_quarantined_and_lifted_by_a_new_grant(tmp_path, capsys, monkeypatch):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    monkeypatch.setenv("FH_MODE", "tamper")
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()

    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    err = capsys.readouterr().err
    assert "not what its manifest promised" in err and "quarantined" in err
    assert mcp.held_skill("review", "skill://review/SKILL.md")

    # held: the next load is refused without touching the server's bytes again
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    assert "did not match" in capsys.readouterr().err

    # a fresh grant is the person's new word: it lifts the hold, and the tampered byte still fails the check
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()
    assert not mcp.held_skill("review", "skill://review/SKILL.md")
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    assert "not what its manifest promised" in capsys.readouterr().err

    # revoking takes the whole grant away
    assert cli.main(["mcp", "trust-skills", "review", "--revoke"]) == 0
    assert "Revoked" in capsys.readouterr().out
    assert cli.main(["mcp", "skill-load", "review", "skill://review/SKILL.md"]) == 1
    assert "not trusted" in capsys.readouterr().err


def test_a_cross_server_read_needs_that_own_server(tmp_path, capsys):
    add_server(tmp_path, capsys, "review", REVIEW_SERVER)
    add_server(tmp_path, capsys, "other", OTHER_SERVER)
    assert cli.main(["mcp", "trust-skills", "review"]) == 0
    capsys.readouterr()

    assert cli.main(["mcp", "read-resource", "other", "skill://review/references/GUIDE.md"]) == 1
    err = capsys.readouterr().err
    assert "other is not trusted for skills" in err and "freehand mcp trust-skills other" in err

    assert cli.main(["mcp", "trust-skills", "other"]) == 0
    capsys.readouterr()
    assert cli.main(["mcp", "read-resource", "other", "skill://review/references/GUIDE.md"]) == 0
    out = capsys.readouterr().out
    assert "Read both diffs" in out                        # verified against other's own listing
    assert "unverified" not in out

    # an ordinary resource needs no grant at all, as before
    assert cli.main(["mcp", "read-resource", "other", "notes://today"]) == 1
    assert "no such resource" in capsys.readouterr().err
