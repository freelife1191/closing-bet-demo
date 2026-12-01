#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""프로젝트 스킬 셋의 고정 사본·정본 경로·호스트 링크가 문서와 같은지 확인한다.

vendor/skills 는 sources.lock.json 과 바이트 단위로 일치해야 하고, 프로젝트 스킬은
.claude/skills/ 가 정본이며 .agents/skills/ 의 같은 이름은 그 정본을 가리키는 링크다.
"""

import json
import re
from pathlib import Path

from scripts import skill_set_lock

REPO_ROOT = Path(__file__).resolve().parents[2]
PROJECT_SKILLS = ("closing-bet-nextjs", "closing-bet-python", "closing-bet-verify")


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, f"frontmatter 가 없다: {path}"
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        if key.strip():
            fields[key.strip()] = value.strip()
    return fields


def test_vendor_skills_match_lock():
    assert skill_set_lock.verify() == []


def test_verifier_detects_an_inconsistent_per_file_hash(monkeypatch, tmp_path):
    manifest = json.loads(skill_set_lock.LOCK_PATH.read_text())
    manifest['sources'][0]['files'][0]['sha256'] = '0' * 64
    changed = tmp_path / 'sources.lock.json'
    changed.write_text(json.dumps(manifest))
    monkeypatch.setattr(skill_set_lock, 'LOCK_PATH', changed)
    assert any('파일' in problem for problem in skill_set_lock.verify())


def test_verifier_reports_duplicate_sources_and_invalid_manifest_json_shape(monkeypatch, tmp_path):
    manifest = json.loads(skill_set_lock.LOCK_PATH.read_text())
    manifest['sources'].append(manifest['sources'][0])
    changed = tmp_path / 'sources.lock.json'
    monkeypatch.setattr(skill_set_lock, 'LOCK_PATH', changed)
    changed.write_text(json.dumps(manifest))
    assert any('중복' in item for item in skill_set_lock.verify())
    changed.write_text('[]')
    assert any('형식' in item for item in skill_set_lock.verify())


def test_vendor_lock_pins_every_source_to_a_commit():
    lock = skill_set_lock.build_lock()
    assert {entry["name"] for entry in lock["sources"]} == {
        source["name"] for source in skill_set_lock.SOURCES
    }
    for entry in lock["sources"]:
        assert re.fullmatch(r"[0-9a-f]{40}", entry["commit"]), entry["name"]
        assert entry["files"], entry["name"]
        skill_md = REPO_ROOT / entry["destination"] / "SKILL.md"
        assert _frontmatter(skill_md)["name"] == entry["name"]


def test_project_skill_names_match_their_directories():
    for name in PROJECT_SKILLS:
        skill_md = REPO_ROOT / ".claude" / "skills" / name / "SKILL.md"
        fields = _frontmatter(skill_md)
        assert fields["name"] == name
        assert len(fields.get("description", "")) > 40, name


def test_agents_skill_links_point_at_the_claude_canonical_copy():
    for name in PROJECT_SKILLS:
        link = REPO_ROOT / ".agents" / "skills" / name
        assert link.is_symlink(), name
        assert Path(link.readlink()).as_posix() == f"../../.claude/skills/{name}", name
        assert (link / "SKILL.md").is_file(), name


def test_project_skills_are_documented():
    claude_md = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    for name in PROJECT_SKILLS + ("closing-bet-reviewer",):
        assert f"`{name}`" in claude_md, name


def test_reviewer_role_is_defined_for_both_hosts():
    claude_role = REPO_ROOT / ".claude" / "agents" / "closing-bet-reviewer.md"
    assert _frontmatter(claude_role)["name"] == "closing-bet-reviewer"
    codex_role = (REPO_ROOT / ".codex" / "agents" / "closing-bet-reviewer.toml").read_text(
        encoding="utf-8"
    )
    assert 'name = "closing-bet-reviewer"' in codex_role
    assert 'sandbox_mode = "read-only"' in codex_role
    assert ".claude/agents/closing-bet-reviewer.md" in codex_role
