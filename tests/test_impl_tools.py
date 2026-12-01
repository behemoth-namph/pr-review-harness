"""Offline tests for skills/issue-to-pr/scripts/impl_tools.py (snapshot + checks) in a throwaway git repo.
Usage: python3 -I tests/test_impl_tools.py
"""
import json
import os
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "issue-to-pr", "scripts", "impl_tools.py")


def sh(args, cwd, check=True):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError(f"{args} failed: {p.stdout}\n{p.stderr}")
    return p


def setup_repo(d):
    env_git = ["-c", "user.name=t", "-c", "user.email=t@t"]
    sh(["git", "init", "-q", "-b", "main"], d)
    os.makedirs(os.path.join(d, "be", "app", "models"))
    os.makedirs(os.path.join(d, "be", "spec", "models"))
    os.makedirs(os.path.join(d, "web"))
    files = {
        ".gitignore": "secret.txt\n.ws/\n",
        "be/app/models/a.rb": "class A; end\n",
        "be/spec/models/a_spec.rb": "# spec\n",
        "web/x.ts": "export const x = 1\n",
    }
    for p, c in files.items():
        with open(os.path.join(d, p), "w") as f:
            f.write(c)
    sh(["git", *env_git, "add", "-A"], d)
    sh(["git", *env_git, "commit", "-q", "-m", "base"], d)
    sh(["git", "switch", "-q", "-c", "feature/1_x"], d)
    # working-tree changes: one tracked edit, one untracked new file, one ignored file
    with open(os.path.join(d, "be/app/models/a.rb"), "a") as f:
        f.write("# changed\n")
    with open(os.path.join(d, "be/app/models/b.rb"), "w") as f:
        f.write("class B; end\n")
    with open(os.path.join(d, "secret.txt"), "w") as f:
        f.write("do not snapshot\n")
    config = {
        "workspaceRoot": ".ws",
        "checks": [
            {"name": "echo-files", "paths": ["be/"], "fileRegex": "\\.rb$", "pathRoot": "be/", "cmd": "echo {files}"},
            {"name": "specs", "paths": ["be/"], "fileRegex": "\\.rb$", "pathRoot": "be/",
             "specMap": [{"from": "^app/(.+)\\.rb$", "to": "spec/\\1_spec.rb"}], "cmd": "echo SPECS {specs}"},
            {"name": "web-untouched", "paths": ["web/"], "cmd": "false"},
            {"name": "service-down", "paths": ["be/"], "cmd": "true", "needsService": "no-such-service-xyz"},
            {"name": "failing", "paths": ["be/"], "cmd": "echo boom >&2; exit 3"},
        ],
    }
    os.makedirs(os.path.join(d, ".claude"))
    with open(os.path.join(d, ".claude", "issue-to-pr.config.json"), "w") as f:
        json.dump(config, f)
    with open(os.path.join(d, ".git", "info", "exclude"), "a") as f:
        f.write(".claude/\n")


def main():
    with tempfile.TemporaryDirectory() as d:
        setup_repo(d)
        head_before = sh(["git", "rev-parse", "HEAD"], d).stdout.strip()
        status_before = sh(["git", "status", "--porcelain"], d).stdout

        os.makedirs(os.path.join(d, ".ws", "ISSUE-1"))
        snap = json.loads(sh([sys.executable, "-I", SCRIPT, "snapshot", "--ws", ".ws/ISSUE-1", "--base", "main", "--round", "1"], d).stdout)
        sha = snap["headSha"]

        # HEAD, index and working tree are untouched
        assert sh(["git", "rev-parse", "HEAD"], d).stdout.strip() == head_before
        assert sh(["git", "status", "--porcelain"], d).stdout == status_before
        assert sh(["git", "diff", "--cached", "--name-only"], d).stdout == ""
        # the snapshot has the tracked edit and the untracked file, not the ignored one
        assert "# changed" in sh(["git", "show", f"{sha}:be/app/models/a.rb"], d).stdout
        assert "class B" in sh(["git", "show", f"{sha}:be/app/models/b.rb"], d).stdout
        assert sh(["git", "show", f"{sha}:secret.txt"], d, check=False).returncode != 0
        changed = open(os.path.join(d, ".ws/ISSUE-1/round-1/changed_files.txt")).read().split()
        assert changed == ["be/app/models/a.rb", "be/app/models/b.rb"], changed
        pr = json.load(open(os.path.join(d, ".ws/ISSUE-1/round-1/pr.json")))
        assert pr["headSha"] == sha and pr["kind"] == "self"

        p = sh([sys.executable, "-I", SCRIPT, "checks", "--ws", ".ws/ISSUE-1", "--base", "main", "--round", "1"], d, check=False)
        assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)  # "failing" fails -> exit 1
        rep = json.load(open(os.path.join(d, ".ws/ISSUE-1/round-1/checks.json")))
        by = {r["name"]: r for r in rep["results"]}
        assert by["echo-files"]["status"] == "pass"
        assert by["echo-files"]["cmd"] == "echo app/models/a.rb app/models/b.rb", by["echo-files"]["cmd"]
        assert by["specs"]["cmd"] == "echo SPECS spec/models/a_spec.rb", by["specs"]["cmd"]  # b has no spec -> not invented
        assert by["web-untouched"]["status"] == "skip"
        assert by["service-down"]["status"] == "not-run"
        assert by["failing"]["status"] == "fail" and "boom" in by["failing"]["outputTail"]

        # without the failing check, a not-run check gives exit 2 (never treated as passed)
        cfg_path = os.path.join(d, ".claude", "issue-to-pr.config.json")
        cfg = json.load(open(cfg_path))
        cfg["checks"] = [c for c in cfg["checks"] if c["name"] != "failing"]
        json.dump(cfg, open(cfg_path, "w"))
        p = sh([sys.executable, "-I", SCRIPT, "checks", "--ws", ".ws/ISSUE-1", "--base", "main", "--round", "2"], d, check=False)
        assert p.returncode == 2, (p.returncode, p.stdout)

        # init re-opens an existing workspace instead of wiping it
        out = json.loads(sh([sys.executable, "-I", SCRIPT, "init", "--issue", "1"], d).stdout)
        assert out["workspace"] == ".ws/ISSUE-1" and not out["resumed"]
        out = json.loads(sh([sys.executable, "-I", SCRIPT, "init", "--issue", "1"], d).stdout)
        assert out["resumed"] and os.path.exists(os.path.join(d, ".ws/ISSUE-1/round-1/checks.json"))
    test_plan_gate()
    test_plan_gate_evidence()
    test_attribution_check()
    test_swap()
    test_pr_body()
    print("impl_tools: all assertions passed")


def tool(args, cwd):
    p = subprocess.run([sys.executable, "-I", SCRIPT, *args], cwd=cwd, capture_output=True, text=True)
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        raise AssertionError(f"{args}: {p.stdout}\n{p.stderr}")


def test_plan_gate_evidence():
    spec = {"conflicts": [], "unresolved": [], "pending_decisions": []}
    slices = [{"id": "S1", "layer": "web_front", "goal": "g", "files": ["x.tsx"]}]
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, ".claude"))
        json.dump({"evidence": {"screenLayers": ["web_front"]}}, open(os.path.join(d, ".claude", "issue-to-pr.config.json"), "w"))
        ws = os.path.join(d, "ws")
        os.makedirs(ws)
        json.dump(spec, open(os.path.join(ws, "spec.json"), "w"))

        def gate_ev(plan):
            json.dump(plan, open(os.path.join(ws, "plan.json"), "w"))
            return tool(["plan-gate", "--ws", "ws"], d)
        code, rep = gate_ev({"slices": slices, "evidence": []})
        assert code == 1 and any("declares no evidence" in e for e in rep["errors"]), rep
        code, rep = gate_ev({"slices": slices, "evidence": [{"id": "E1", "kind": "output", "title": "log", "ac": ["AC1"]}]})
        assert code == 1 and any("web_front but declares no screen/flow evidence" in e for e in rep["errors"]), rep
        code, rep = gate_ev({"slices": slices, "evidence": [{"id": "E1", "kind": "screen", "title": "list", "ac": ["AC1"], "front": "web"}]})
        assert code == 1 and any("needs front and route or steps" in e for e in rep["errors"]), rep
        code, rep = gate_ev({"slices": slices, "evidence": [{"id": "E1", "kind": "screen", "title": "list", "ac": ["AC1"],
                                                               "front": "web", "route": "invoices"}]})
        assert code == 0, rep


def test_swap():
    with tempfile.TemporaryDirectory() as d:
        g = ["-c", "user.name=t", "-c", "user.email=t@t"]
        sh(["git", "init", "-q", "-b", "main"], d)
        for p, c in {"keep.txt": "same\n", "mod.tsx": "old\n", "gone.rb": "deleted later\n", "run.sh": "#!/bin/sh\n"}.items():
            open(os.path.join(d, p), "w").write(c)
        os.chmod(os.path.join(d, "run.sh"), 0o755)
        sh(["git", *g, "add", "-A"], d)
        sh(["git", *g, "commit", "-q", "-m", "base"], d)
        sh(["git", "switch", "-q", "-c", "f"], d)
        open(os.path.join(d, "mod.tsx"), "w").write("new\n")
        os.makedirs(os.path.join(d, "pages"))
        open(os.path.join(d, "pages", "added.tsx"), "w").write("added\n")
        os.unlink(os.path.join(d, "gone.rb"))
        os.makedirs(os.path.join(d, ".claude"))
        json.dump({"evidence": {"beforeBlockers": []}}, open(os.path.join(d, ".claude", "issue-to-pr.config.json"), "w"))
        with open(os.path.join(d, ".git", "info", "exclude"), "a") as f:
            f.write(".claude/\nws/\n")
        snap = json.loads(sh([sys.executable, "-I", SCRIPT, "snapshot", "--ws", "ws", "--base", "main", "--round", "1"], d).stdout)["headSha"]
        status_before = sh(["git", "status", "--porcelain"], d).stdout

        code, rep = tool(["swap", "--ws", "ws", "--base", "main", "--snapshot", snap, "--to", "base"], d)
        assert code == 0 and rep["status"] == "base", rep
        assert open(os.path.join(d, "mod.tsx")).read() == "old\n"
        assert open(os.path.join(d, "gone.rb")).read() == "deleted later\n"
        assert not os.path.exists(os.path.join(d, "pages", "added.tsx"))
        # a second swap to base is refused: the tree no longer equals the snapshot
        code, rep = tool(["swap", "--ws", "ws", "--base", "main", "--snapshot", snap, "--to", "base"], d)
        assert code == 1 and rep["status"] == "refused", rep

        code, rep = tool(["swap", "--ws", "ws", "--base", "main", "--snapshot", snap, "--to", "snapshot"], d)
        assert code == 0 and rep["status"] == "snapshot", rep
        assert open(os.path.join(d, "mod.tsx")).read() == "new\n"
        assert open(os.path.join(d, "pages", "added.tsx")).read() == "added\n"
        assert not os.path.exists(os.path.join(d, "gone.rb"))
        assert os.access(os.path.join(d, "run.sh"), os.X_OK)
        assert sh(["git", "status", "--porcelain"], d).stdout == status_before

        # a change that includes a blocker path (e.g. a migration) cannot show "before"
        json.dump({"evidence": {"beforeBlockers": ["^pages/"]}}, open(os.path.join(d, ".claude", "issue-to-pr.config.json"), "w"))
        code, rep = tool(["swap", "--ws", "ws", "--base", "main", "--snapshot", snap, "--to", "base"], d)
        assert code == 2 and rep["blockers"] == ["pages/added.tsx"], rep
        assert open(os.path.join(d, "mod.tsx")).read() == "new\n"  # nothing touched


def test_pr_body():
    template = ["## 概要", "", "Closes #{issue}", "", "<何を・なぜ変えたか>", "", "## 画面・動作の確認", "", "{{evidence}}",
                "", "## 検証", "", "{{checks}}"]
    cfg = {"git": {"aiAttribution": False, "prBodyTemplate": template},
           "checks": [{"name": "RSpec", "summaryRegex": r"\d+ examples?, \d+ failures?"}],
           "evidence": {"labels": {"before": "変更前", "after": "変更後", "notRun": "未実施", "skipped": "対象外"},
                        "logFilters": ["level=warning msg=.*is obsolete"]}}
    good = ("## 概要\n\nCloses #7\n\n請求一覧に列を追加した。\n\n## 画面・動作の確認\n\n{{evidence}}\n\n## 検証\n\n{{checks}}\n")
    checks = {"round": 2, "results": [
        {"name": "RSpec", "status": "pass", "cmd": "rspec spec/a_spec.rb",
         "outputTail": "....\n\nFinished in 1.2 seconds\n4 examples, 0 failures\n" + os.path.expanduser("~") + "/secret/app.rb:1\n"
                       + 'time="x" level=warning msg="docker-compose.yml: the attribute `version` is obsolete"\n'},
        {"name": "tsc", "status": "not-run", "note": "service down", "cmd": None},
        {"name": "ESLint", "status": "skip", "note": "no changed file in scope", "cmd": None},
        {"name": "Jest", "status": "skip", "note": "no changed file in scope", "cmd": None}]}
    manifest = {"items": [
        {"id": "E1", "title": "請求一覧", "ac": ["AC1"], "status": "captured",
         "files": [{"path": "evidence/E1-before.png", "role": "before"}, {"path": "evidence/E1-after.png", "role": "after"}]},
        {"id": "E2", "title": "CSV 出力", "ac": ["AC2"], "status": "captured",
         "files": [{"path": "evidence/E2-output.txt", "role": "output", "caption": "生成された CSV"}]}]}
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, ".claude"))
        json.dump(cfg, open(os.path.join(d, ".claude", "issue-to-pr.config.json"), "w"))
        ws = os.path.join(d, "ws")
        os.makedirs(os.path.join(ws, "evidence"))
        os.makedirs(os.path.join(ws, "round-2"))
        json.dump(checks, open(os.path.join(ws, "round-2", "checks.json"), "w"))
        json.dump({"input": {"issue": 7}}, open(os.path.join(ws, "state.json"), "w"))
        json.dump({"evidence": [{"id": "E1"}, {"id": "E2"}]}, open(os.path.join(ws, "plan.json"), "w"))
        json.dump(manifest, open(os.path.join(ws, "evidence", "manifest.json"), "w"))
        for n in ("E1-before.png", "E1-after.png"):
            open(os.path.join(ws, "evidence", n), "wb").write(b"\x89PNG")
        open(os.path.join(ws, "evidence", "E2-output.txt"), "w").write("id,amount\n1,100\n")

        def body(draft, *extra):
            open(os.path.join(ws, "pr-body.md"), "w").write(draft)
            return tool(["pr-body", "--ws", "ws", "--round", "2", *extra], d)

        code, rep = body(good, "--local")
        assert code == 0, rep
        out = open(os.path.join(ws, "pr-body.local.md")).read()
        assert "| 変更前 | 変更後 |" in out and "evidence/E1-after.png" in out
        assert "| RSpec | PASS | 4 examples, 0 failures |" in out and "| tsc | 未実施 | service down |" in out
        assert "<details><summary>Log: RSpec</summary>" in out and "1,100" in out
        assert "| ESLint |" not in out and "対象外: ESLint, Jest" in out          # skipped checks: one line, not rows
        assert "is obsolete" not in out and os.path.expanduser("~") not in out    # noise and local paths removed
        assert "~/secret/app.rb:1" in out

        code, rep = body(good)  # real PR: images must be uploaded first
        assert code == 2 and set(rep["pendingUploads"]) == {"E1-before.png", "E1-after.png"}, rep
        json.dump({"E1-before.png": "https://github.com/user-attachments/assets/aaa", "E1-after.png": "https://github.com/user-attachments/assets/bbb"},
                  open(os.path.join(ws, "evidence", "uploads.json"), "w"))
        code, rep = body(good)
        assert code == 0, rep
        assert "![E1-after.png](https://github.com/user-attachments/assets/bbb)" in open(os.path.join(ws, "pr-body.final.md")).read()

        # template placeholder left, heading missing, no closing reference, attribution, missing {{checks}}
        bad = "## 概要\n\n<何を・なぜ変えたか>\n\n{{evidence}}\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)\n"
        code, rep = body(bad, "--local")
        errs = "\n".join(rep["errors"])
        for want in ("{{checks}}", "heading missing: ## 検証", "placeholder left", "closing reference", "AI attribution"):
            assert want in errs, (want, errs)
        assert code == 1

        # planned evidence missing from the manifest; a missing image file; a non-attachment URL
        json.dump({"evidence": [{"id": "E1"}, {"id": "E2"}, {"id": "E3"}]}, open(os.path.join(ws, "plan.json"), "w"))
        os.unlink(os.path.join(ws, "evidence", "E1-before.png"))
        json.dump({"E1-before.png": "https://example.com/x.png", "E1-after.png": "https://github.com/user-attachments/assets/bbb"},
                  open(os.path.join(ws, "evidence", "uploads.json"), "w"))
        code, rep = body(good, "--stacked-pr", "42")
        errs = "\n".join(rep["errors"])
        for want in ("E3: planned evidence", "E1-before.png does not exist", "not a GitHub attachment", "#42"):
            assert want in errs, (want, errs)


def test_attribution_check():
    def check(ws, cfg, commit=None, body=None):
        os.makedirs(os.path.join(ws, ".claude"), exist_ok=True)
        json.dump(cfg, open(os.path.join(ws, ".claude", "issue-to-pr.config.json"), "w"))
        for name, text in (("commit-msg.txt", commit), ("pr-body.md", body)):
            path = os.path.join(ws, "w", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if text is None:
                if os.path.exists(path):
                    os.unlink(path)
            else:
                open(path, "w", encoding="utf8").write(text)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "attribution-check", "--ws", "w"], cwd=ws, capture_output=True, text=True)
        return p.returncode, json.loads(p.stdout)

    off = {"git": {"aiAttribution": False}}
    clean_commit = "[123] 請求一覧に列を追加する\n\nCo-Authored-By: Taro Yamada <taro@example.com>\n"
    clean_body = "## 概要\n\nclose #123\n"
    with tempfile.TemporaryDirectory() as ws:
        code, rep = check(ws, off, clean_commit, clean_body)  # a human co-author is fine
        assert code == 0 and rep["status"] == "clean", rep
        code, rep = check(ws, off, clean_commit + "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n", clean_body)
        assert code == 1 and rep["found"]["commit-msg.txt"][0]["line"] == 4, rep
        code, rep = check(ws, off, clean_commit, clean_body + "\n\U0001F916 Generated with [Claude Code](https://claude.com/claude-code)\n")
        assert code == 1 and "pr-body.md" in rep["found"], rep
        code, rep = check(ws, off, clean_commit, None)  # cannot verify -> never passes
        assert code == 2 and rep["missing"] == ["pr-body.md"], rep
        code, rep = check(ws, {}, clean_commit + "co-authored-by: claude <noreply@anthropic.com>\n", clean_body)  # default is off
        assert code == 1, rep
        code, rep = check(ws, {"git": {"aiAttribution": True}}, "Co-Authored-By: Claude <noreply@anthropic.com>\n", clean_body)
        assert code == 0 and rep["status"] == "allowed", rep


def gate(ws, spec, plan):
    json.dump(spec, open(os.path.join(ws, "spec.json"), "w"))
    json.dump(plan, open(os.path.join(ws, "plan.json"), "w"))
    p = subprocess.run([sys.executable, "-I", SCRIPT, "plan-gate", "--ws", ws], capture_output=True, text=True)
    return p.returncode, json.load(open(os.path.join(ws, "plan-gate.json")))


def test_plan_gate():
    spec = {"requirements": [{"id": "R1"}], "conflicts": [{"description": "body vs code", "winner": "body", "reason": "r"}],
            "unresolved": [{"text": "base class or not?", "why": "w"}], "pending_decisions": [{"text": "migration policy", "source": "#1"}]}
    q1 = {"id": "Q1", "question": "migration?", "options": [{"label": "a", "consequence": "x"}, {"label": "b", "consequence": "y"}], "draft": "移行方針は？"}
    ok_items = [{"id": "C1", "core": False, "disposition": "settled", "reason": "body wins"},
                {"id": "U1", "core": False, "disposition": "assumption", "ref": "A1", "reason": "precedent"},
                {"id": "PD1", "core": True, "disposition": "question", "ref": "Q1", "reason": "changes data"}]
    plan = {"open_questions": [q1], "assumptions": [{"id": "A1", "text": "no base class", "why": "w"}], "spec_items": ok_items, "blocked_reason": ""}
    with tempfile.TemporaryDirectory() as ws:
        # an unanswered question -> stop and ask (exit 2), drafts written for the user to post
        code, rep = gate(ws, spec, plan)
        assert code == 2 and rep["status"] == "needs-answers", rep
        assert "移行方針は？" in open(os.path.join(ws, "issue-questions.md")).read()
        assert "| PD1 | pending decision |" in open(os.path.join(ws, "spec-items.md")).read()
        # an answer that did not come from the user does not count (no self-answering in local-only runs)
        code, rep = gate(ws, spec, {**plan, "open_questions": [{**q1, "answer": "a", "answered_by": "orchestrator"}]})
        assert code == 2, rep
        # answered by the user -> ready (exit 0), stale drafts removed
        code, rep = gate(ws, spec, {**plan, "open_questions": [{**q1, "answer": "a", "answered_by": "user"}]})
        assert code == 0 and rep["status"] == "ready", rep
        assert not os.path.exists(os.path.join(ws, "issue-questions.md"))
        # a spec item the plan forgot -> invalid (exit 1)
        code, rep = gate(ws, spec, {**plan, "spec_items": ok_items[:2]})
        assert code == 1 and any(e.startswith("PD1: spec item not handled") for e in rep["errors"]), rep
        # a core item assumed away -> invalid
        bad = [*ok_items[:2], {"id": "PD1", "core": True, "disposition": "assumption", "ref": "A1", "reason": "guess"}]
        code, rep = gate(ws, spec, {**plan, "spec_items": bad})
        assert code == 1 and any("core item cannot be 'assumption'" in e for e in rep["errors"]), rep
        # an open point cannot be 'settled'; a question needs two options and a draft
        bad = [ok_items[0], {"id": "U1", "core": False, "disposition": "settled", "reason": "x"}, ok_items[2]]
        code, rep = gate(ws, spec, {**plan, "spec_items": bad, "open_questions": [{"id": "Q1", "question": "?", "options": [], "draft": ""}]})
        assert code == 1 and len(rep["errors"]) == 3, rep["errors"]
        # blocked -> stop (exit 2) with the blocked draft; blocked without a reason is invalid
        blk = [*ok_items[:2], {"id": "PD1", "core": True, "disposition": "blocked", "reason": "owner must decide", "draft": "Aで確定してください"}]
        code, rep = gate(ws, spec, {**plan, "open_questions": [], "spec_items": blk, "blocked_reason": "migration policy undecided"})
        assert code == 2 and rep["status"] == "blocked", rep
        assert "Aで確定してください" in open(os.path.join(ws, "issue-questions.md")).read()
        code, rep = gate(ws, spec, {**plan, "open_questions": [], "spec_items": blk, "blocked_reason": ""})
        assert code == 1, rep


if __name__ == "__main__":
    main()
