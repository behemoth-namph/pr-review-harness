"""The model each workflow passes per agent (MODELS) must equal the `model:` line of agents/<name>.md.

Usage: python3 -I tests/test_agent_models.py
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = [
    ROOT / "skills/issue-to-pr/scripts/impl-review.workflow.js",
    ROOT / "skills/pr-review/scripts/pr-review.workflow.js",
]
EXPECTED = {"impl-planner": "fable", "impl-developer": "opus", "impl-evidence": "opus"}  # spawned by the SKILL, not by a workflow


def frontmatter_model(name):
    text = (ROOT / "agents" / f"{name}.md").read_text(encoding="utf-8")
    m = re.search(r"^model:\s*(\S+)\s*$", text.split("---")[1], re.M)
    assert m, f"agents/{name}.md has no model line"
    return m.group(1)


def main():
    for wf in WORKFLOWS:
        m = re.search(r"const MODELS = \{(.*?), \.\.\.\(CFG\.models \|\| \{\}\) \}", wf.read_text(encoding="utf-8"))
        assert m, f"{wf.name}: MODELS map not found"
        pairs = dict(re.findall(r"'([\w-]+)':\s*'([\w-]+)'", m.group(1)))
        assert pairs, f"{wf.name}: MODELS map is empty"
        for name, model in pairs.items():
            assert frontmatter_model(name) == model, f"{wf.name}: {name} = {model}, agents/{name}.md says {frontmatter_model(name)}"
    for name, model in EXPECTED.items():
        assert frontmatter_model(name) == model, f"agents/{name}.md: expected {model}"
    skill = (ROOT / "skills/issue-to-pr/SKILL.md").read_text(encoding="utf-8")
    assert 'Spawn `impl-planner` with `model: "fable"`' in skill
    assert 'Spawn one `impl-developer` per slice, with `model: "opus"`' in skill
    assert 'Spawn `impl-evidence` with `model: "opus"`' in skill
    print("agent models: all assertions passed")


if __name__ == "__main__":
    main()
