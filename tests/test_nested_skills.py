"""A collection may group its skills, so a root is read one directory below itself as well. A directory that holds
a SKILL.md is that skill's own and is not walked into, so a group's support files stay support files."""
from pathlib import Path

from freehand import session


def skill(root: Path, rel: str, name: str | None = None, description: str = "does a thing", extra: str = "") -> Path:
    folder = root / rel
    folder.mkdir(parents=True, exist_ok=True)
    fields = f"name: {name or folder.name}\n" + (f"description: {description}\n" if description else "") + extra
    (folder / "SKILL.md").write_text(f"---\n{fields}---\n# body\n", encoding="utf-8")
    return folder / "SKILL.md"


def project(root: Path) -> dict:
    return {s["name"]: s for s in session.skills(root, project=True)}


def test_a_grouped_skill_is_found_beside_a_flat_one(tmp_path):
    root = tmp_path / ".agents" / "skills"
    skill(root, "engineering/tdd", description="test first")
    skill(root, "pr", description="write a PR")
    found = project(tmp_path)
    assert set(found) == {"tdd", "pr"}
    assert found["tdd"]["path"].endswith("engineering/tdd/SKILL.md")
    assert found["tdd"]["source"] == "project"
    # an untrusted folder is not read for its own skills, grouped or not
    assert session.skills(tmp_path, project=False) == []


def test_only_one_directory_below_a_root_is_a_skill(tmp_path):
    skill(tmp_path / ".agents" / "skills", "a/b/c")
    assert project(tmp_path) == {}


def test_a_skills_own_directory_is_not_walked_into(tmp_path):
    root = tmp_path / ".agents" / "skills"
    skill(root, "tdd", description="test first")
    skill(root, "tdd/examples/fixture", description="an example of a skill")
    skill(root, "tdd/examples/fixture/deeper", description="two levels inside a skill")
    assert set(project(tmp_path)) == {"tdd"}


def test_build_output_is_not_walked(tmp_path):
    root = tmp_path / ".agents" / "skills"
    for noisy in ("node_modules/pkg", "dist/pkg", ".venv/pkg", "__pycache__/pkg", ".git/pkg", "build/pkg"):
        skill(root, noisy, description="not a skill")
    skill(root, "real", description="the only skill here")
    assert set(project(tmp_path)) == {"real"}


def test_a_grouped_skill_has_to_say_what_it_does(tmp_path):
    root = tmp_path / ".agents" / "skills"
    skill(root, "group/anonymous", description="")
    skill(root, "group/known", description="it works")
    skill(root, "loose", description="")           # a skill at the first level keeps the lenient rule
    assert set(project(tmp_path)) == {"known", "loose"}


def test_a_grouped_skill_can_ask_to_be_quiet(default_profile):
    root = default_profile.parent / ".agents" / "skills"
    skill(root, "engineering/tdd", description="test first", extra="disable-model-invocation: true\n")
    found = project(default_profile.parent)
    assert found["tdd"]["source"] == "shared"
    assert found["tdd"]["model_invocation"] is False
    assert "tdd" not in session.context_block(default_profile.parent)


def test_a_later_root_has_the_last_word(default_profile):
    home = default_profile.parent
    skill(home / ".agents" / "skills", "shared/release", description="from the shared root")
    skill(home / ".freehand" / "skills", "mine/release", description="from Freehand's own root")
    found = project(home)
    assert found["release"]["description"] == "from Freehand's own root"


def test_a_root_offers_no_more_skills_than_it_reads(tmp_path):
    root = tmp_path / ".agents" / "skills"
    for n in range(session.SKILLS_CAP + 10):
        skill(root, f"skill-{n:03}", description="a skill")
    assert len(project(tmp_path)) == session.SKILLS_CAP


def test_a_root_does_not_read_past_its_groups(tmp_path):
    root = tmp_path / ".agents" / "skills"
    for n in range(session.SKILL_DIRS_CAP + 10):
        skill(root, f"group-{n:03}/skill-{n:03}", description="a grouped skill")
    found = project(tmp_path)
    assert len(found) == session.SKILLS_CAP
    assert f"skill-{session.SKILL_DIRS_CAP + 9:03}" not in found      # it stopped reading the root


def test_one_group_offers_no_more_skills_than_the_root_does(tmp_path):
    root = tmp_path / ".agents" / "skills"
    for n in range(session.SKILLS_CAP + 10):
        skill(root, f"group/skill-{n:03}", description="a grouped skill")
    found = project(tmp_path)
    assert len(found) == session.SKILLS_CAP
    assert f"skill-{session.SKILLS_CAP:03}" not in found      # it stopped reading inside the one group


def test_a_directory_with_a_skill_md_is_the_skill_not_a_group(tmp_path):
    root = tmp_path / ".agents" / "skills"
    skill(root, "engineering", description="introduces the collection")
    skill(root, "engineering/tdd", description="test first")
    assert set(project(tmp_path)) == {"engineering"}          # a directory holding a SKILL.md is not walked into
