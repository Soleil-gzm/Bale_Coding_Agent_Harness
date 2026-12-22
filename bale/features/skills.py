"""Skill 渐进加载。

skill 是一段写给 agent 的操作说明，放在 .bale/skills/<name>/SKILL.md：

    ---
    name: release-notes
    description: How to write release notes for this repo
    ---
    正文：具体步骤……

prefix 里只放每个 skill 的名字和一句描述，正文要等模型调用 load_skill 才读进来。
skill 再多，常驻 prompt 的也只是几行目录。skill 只是文本，不会执行任何代码，
所以可以直接从仓库里读取。
"""

from pathlib import Path

from ..workspace import clip

LOAD_SKILL_NAME = "load_skill"
SKILL_DIR = Path(".bale") / "skills"
MAX_SKILL_CHARS = 6000

LOAD_SKILL_SPEC = {
    "schema": {"name": "str"},
    "risky": False,
    "description": "Load the full instructions of one skill listed under Skills.",
}


def _parse_skill(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    meta = {}
    body = text
    if text.startswith("---"):
        header, _, body = text[3:].partition("\n---")
        for line in header.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = value.strip().strip("'\"")
    name = meta.get("name") or path.parent.name
    return {
        "name": name,
        "description": meta.get("description", "").strip() or "(no description)",
        "body": body.lstrip("\n"),
        "path": str(path),
    }


def discover_skills(root):
    skills = {}
    for path in sorted((Path(root) / SKILL_DIR).glob("*/SKILL.md")):
        skill = _parse_skill(path)
        skills[skill["name"]] = skill
    return skills


def render_skill_index(skills):
    if not skills:
        return ""
    lines = ["Skills (call load_skill with the name to read one before following it):"]
    lines.extend(f"- {name}: {skill['description']}" for name, skill in sorted(skills.items()))
    return "\n".join(lines)


def load_skill(skills, name):
    skill = skills.get(str(name).strip())
    if skill is None:
        known = ", ".join(sorted(skills)) or "none"
        raise ValueError(f"unknown skill: {name}; available: {known}")
    return clip(f"# skill: {skill['name']}\n\n{skill['body']}", MAX_SKILL_CHARS)
