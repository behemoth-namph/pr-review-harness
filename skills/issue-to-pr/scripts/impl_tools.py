#!/usr/bin/env python3
"""Deterministic helpers for the issue-to-pr skill (no AI, never writes to GitHub, never moves refs).

Usage (run inside the target repository):
  python3 -I impl_tools.py init     (--issue N | --prompt-file F) [--slug S] [--config C]
  python3 -I impl_tools.py snapshot --ws W --base REF --round N
  python3 -I impl_tools.py checks   --ws W --base REF --round N [--config C]
  python3 -I impl_tools.py plan-gate --ws W [--config C]
  python3 -I impl_tools.py attribution-check --ws W [--config C]
  python3 -I impl_tools.py swap     --ws W --base REF --snapshot SHA --to base|snapshot [--config C]
  python3 -I impl_tools.py pr-body  --ws W --round N [--local] [--allow-missing-uploads] [--stacked-pr M] [--config C]

init      Creates (or re-opens) the workspace, prints the loaded config, git state and any saved state.json.
snapshot  Records the working tree (tracked + untracked, not ignored) as a dangling commit object WITHOUT touching
          HEAD, the index or the working tree, so reviewers can `git show <sha>:path` exactly as with a PR head.
          Writes <ws>/round-N/{diff.patch, changed_files.txt, pr.json}.
checks    Runs the configured deterministic checks (lint / type-check / tests / security) on the changed files and
          writes <ws>/round-N/checks.json. Exit code: 0 all passed or skipped, 1 something failed, 2 something could not run.
plan-gate Checks the planner output <ws>/plan.json against <ws>/spec.json: every conflict (C1..), unresolved point (U1..) and
          pending decision (PD1..) of the spec is handled, a core item is never assumed away, every question has options and a
          draft for the issue, and the planned evidence covers the change (screen/flow evidence when a screen layer changes). Writes <ws>/plan-gate.json, <ws>/spec-items.md and, when the user must act,
          <ws>/issue-questions.md (drafts only; nothing is posted). Exit code: 0 ready (nothing left to ask), 1 the plan is
          invalid (send it back to the planner), 2 stop and ask the user (blocked, or questions without the user's answer).
attribution-check  When git.aiAttribution is not true, fails if <ws>/commit-msg.txt or <ws>/pr-body.md contains an AI
          attribution (Co-Authored-By Claude/Anthropic, "Generated with Claude Code", the robot emoji, claude.com/claude-code).
          Exit code: 0 clean (or attribution allowed), 1 attribution found, 2 a file is missing (cannot verify).
swap      For "before" screenshots: --to base writes the base version of every file the change touched (added files are
          removed) so the running dev servers serve the old code; --to snapshot writes them back from the snapshot and
          verifies the working tree equals the snapshot tree. Refuses --to base unless the tree equals the snapshot.
          Exit code: 0 done, 1 refused / verification failed, 2 "before" impossible (a path matches evidence.beforeBlockers).
pr-body   Renders <ws>/pr-body.md (written by the orchestrator, with {{checks}} and {{evidence}}) into
          <ws>/pr-body.final.md (images = uploaded URLs) or, with --local, <ws>/pr-body.local.md (images = local paths).
          Fails on missing template headings, surviving template placeholders, a missing closing reference, an AI
          attribution, or an evidence file that does not exist. Exit code: 0 ready, 1 invalid, 2 images not uploaded yet.

Standard library only.
"""
import argparse
import datetime
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile

DEFAULT_CONFIG_PATH = ".claude/issue-to-pr.config.json"
DEFAULTS = {
    "workspaceRoot": ".claude/planning/issue-to-pr",
    "git": {"defaultBase": "main"},
    "checks": [],
}
OUTPUT_TAIL = 4000  # characters of command output kept per check


def run(cmd, check=True, env=None, cwd=None):
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=cwd)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{p.stderr.strip()}")
    return p.stdout


def load_config(path):
    if not os.path.exists(path):
        return dict(DEFAULTS), False
    try:
        with open(path, encoding="utf8") as f:
            user = json.load(f)
    except json.JSONDecodeError as e:
        sys.exit(f"Invalid JSON in {path}: {e}")
    cfg = {**DEFAULTS, **user}
    cfg["git"] = {**DEFAULTS["git"], **user.get("git", {})}
    return cfg, True


def slugify(text, limit=40):
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return (s[:limit].rstrip("_")) or "task"


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- init
def cmd_init(a):
    cfg, loaded = load_config(a.config)
    if a.issue:
        name = f"ISSUE-{a.issue}"
    else:
        if not a.prompt_file or not os.path.exists(a.prompt_file):
            sys.exit("--prompt-file is missing or does not exist")
        with open(a.prompt_file, encoding="utf8") as f:
            prompt = f.read()
        name = f"PROMPT-{a.slug or slugify(prompt.splitlines()[0] if prompt.strip() else 'task')}"
    ws = os.path.join(cfg["workspaceRoot"], name)
    os.makedirs(ws, exist_ok=True)
    if not a.issue:
        with open(os.path.join(ws, "prompt.md"), "w", encoding="utf8") as f:
            f.write(prompt)

    status = run(["git", "status", "--porcelain"]).splitlines()
    git = {
        "branch": run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip(),
        "head": run(["git", "rev-parse", "HEAD"]).strip(),
        "clean": not status,
        "dirtyFiles": [l[3:] for l in status][:30],
        "worktrees": run(["git", "worktree", "list", "--porcelain"]).count("worktree "),
    }
    try:
        repo = run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"]).strip()
    except (RuntimeError, FileNotFoundError) as e:
        repo = None
        git["ghError"] = str(e)[:200]
    state_path = os.path.join(ws, "state.json")
    state = read_json(state_path)
    if state is None:
        state = {"created": datetime.datetime.now().isoformat(timespec="seconds"),
                 "input": {"issue": a.issue} if a.issue else {"promptFile": os.path.join(ws, "prompt.md")},
                 "phase": "P0", "round": 0}
        write_json(state_path, state)
        resumed = False
    else:
        resumed = True
    print(json.dumps({"workspace": ws, "repo": repo, "configLoaded": loaded, "config": cfg,
                      "git": git, "resumed": resumed, "state": state}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- snapshot
def merge_base(base):
    return run(["git", "merge-base", base, "HEAD"]).strip()


def snapshot_commit():
    """Commit object of the current working tree (tracked + untracked, honouring .gitignore). No ref is moved."""
    fd, tmp_index = tempfile.mkstemp(prefix="issue-to-pr-index-")
    os.close(fd)
    os.unlink(tmp_index)  # git creates it; an empty existing file is rejected as a corrupt index
    env = {**os.environ, "GIT_INDEX_FILE": tmp_index}
    try:
        run(["git", "read-tree", "HEAD"], env=env)
        run(["git", "add", "-A"], env=env)  # whole tree, whatever the cwd
        tree = run(["git", "write-tree"], env=env).strip()
    finally:
        if os.path.exists(tmp_index):
            os.unlink(tmp_index)
    head = run(["git", "rev-parse", "HEAD"]).strip()
    env_c = {**os.environ, "GIT_AUTHOR_NAME": "issue-to-pr", "GIT_AUTHOR_EMAIL": "issue-to-pr@localhost",
             "GIT_COMMITTER_NAME": "issue-to-pr", "GIT_COMMITTER_EMAIL": "issue-to-pr@localhost"}
    return run(["git", "commit-tree", tree, "-p", head, "-m", "issue-to-pr review snapshot"], env=env_c).strip()


def cmd_snapshot(a):
    base_sha = merge_base(a.base)
    sha = snapshot_commit()
    out = os.path.join(a.ws, f"round-{a.round}")
    os.makedirs(out, exist_ok=True)
    diff = run(["git", "diff", "--no-color", base_sha, sha])
    files = run(["git", "diff", "--name-only", base_sha, sha]).split()
    with open(os.path.join(out, "diff.patch"), "w", encoding="utf8") as f:
        f.write(diff)
    with open(os.path.join(out, "changed_files.txt"), "w", encoding="utf8") as f:
        f.write("\n".join(files) + ("\n" if files else ""))
    plan_path = os.path.join(a.ws, "plan.md")
    plan = open(plan_path, encoding="utf8").read() if os.path.exists(plan_path) else "(no plan.md)"
    state = read_json(os.path.join(a.ws, "state.json"), {})
    # Same shape the pr-review agents expect from pr.json; the "author" is the harness itself and the
    # description is the approved plan (its declared assumptions must not be reported as missing).
    write_json(os.path.join(out, "pr.json"), {
        "kind": "self", "number": state.get("input", {}).get("issue"), "title": state.get("title", ""),
        "author": "issue-to-pr harness (not opened yet)", "body": plan, "comments": [], "reviews": [],
        "reviewComments": [], "baseRef": a.base, "headSha": sha,
    })
    print(json.dumps({"headSha": sha, "baseSha": base_sha, "baseRef": a.base, "dir": out,
                      "changedFiles": len(files), "diffLines": diff.count("\n")}, indent=2))


# ---------------------------------------------------------------- checks
def changed_files(base):
    mb = merge_base(base)
    tracked = run(["git", "diff", "--name-only", "--diff-filter=d", mb]).split()
    untracked = run(["git", "ls-files", "--others", "--exclude-standard"]).split()
    return sorted(set(tracked) | set(untracked))


def matches(path, patterns):
    for p in patterns:
        if p.endswith("/") and path.startswith(p):
            return True
        if fnmatch.fnmatch(path, p):
            return True
    return False


def docker_services():
    try:
        return set(run(["docker", "compose", "ps", "--status", "running", "--services"]).split())
    except (RuntimeError, FileNotFoundError):
        return set()


def expand(check, files):
    """Returns (command or None, note). Paths are made relative to check.pathRoot when given."""
    own = [f for f in files if matches(f, check.get("paths", ["*"]))]
    if check.get("fileRegex"):
        rx = re.compile(check["fileRegex"])
        own = [f for f in own if rx.search(f)]
    if not own:
        return None, "no changed file in scope"
    root = check.get("pathRoot", "")
    rel = [f[len(root):] if root and f.startswith(root) else f for f in own]
    cmd = check["cmd"]
    if "{specs}" in cmd:
        specs = set()
        spec_rx = re.compile(check.get("specRegex", r"^spec/.+_spec\.rb$"))
        for f in rel:
            if spec_rx.search(f):
                specs.add(f)
            for m in check.get("specMap", []):
                if re.search(m["from"], f):
                    specs.add(re.sub(m["from"], m["to"], f))
        specs = sorted(s for s in specs if os.path.exists(os.path.join(root, s)))
        if not specs:
            return None, "no spec file found for the changed files (report it: is a test missing?)"
        cmd = cmd.replace("{specs}", " ".join(shlex.quote(s) for s in specs))
    cmd = cmd.replace("{files_csv}", shlex.quote(",".join(rel)))
    cmd = cmd.replace("{files}", " ".join(shlex.quote(f) for f in rel))
    return cmd, f"{len(rel)} file(s)"


def cmd_checks(a):
    cfg, _ = load_config(a.config)
    files = changed_files(a.base)
    services = None
    results = []
    for c in cfg.get("checks", []):
        cmd, note = expand(c, files)
        entry = {"name": c["name"], "status": "skip", "note": note, "cmd": cmd}
        if cmd is None:
            results.append(entry)
            continue
        need = c.get("needsService")
        if need:
            services = docker_services() if services is None else services
            if need not in services:
                entry.update(status="not-run", note=f"docker compose service '{need}' is not running (start it: docker compose up -d)")
                results.append(entry)
                continue
        try:
            p = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=c.get("cwd") or None,
                               timeout=c.get("timeoutSec", 900))
            out = (p.stdout + p.stderr)[-OUTPUT_TAIL:]
            entry.update(status="pass" if p.returncode == 0 else "fail", exitCode=p.returncode, outputTail=out)
        except subprocess.TimeoutExpired:
            entry.update(status="not-run", note=f"timed out after {c.get('timeoutSec', 900)}s")
        results.append(entry)
    report = {"round": a.round, "base": a.base, "changedFiles": files, "results": results,
              "summary": {s: sum(1 for r in results if r["status"] == s) for s in ("pass", "fail", "not-run", "skip")}}
    write_json(os.path.join(a.ws, f"round-{a.round}", "checks.json"), report)
    for r in results:
        print(f"{r['status'].upper():8} {r['name']}  ({r['note']})" + (f"  exit={r.get('exitCode')}" if "exitCode" in r else ""))
    print(json.dumps(report["summary"]))
    sys.exit(1 if report["summary"]["fail"] else 2 if report["summary"]["not-run"] else 0)


# ---------------------------------------------------------------- plan-gate
SPEC_KINDS = (("C", "conflicts", "conflict"), ("U", "unresolved", "unresolved"), ("PD", "pending_decisions", "pending decision"))
DISPOSITIONS = {"settled", "assumption", "question", "out_of_scope", "blocked"}


def spec_item_text(kind, item):
    if kind == "C":
        return item.get("description", "")
    return item.get("text", "")


EVIDENCE_KINDS = {"screen", "flow", "output"}


def evidence_errors(plan, cfg):
    """Every plan with slices says how the result will be shown to the reviewer; screen layers need screenshots."""
    errors = []
    slices = plan.get("slices") or []
    ev = plan.get("evidence") or []
    if not slices:
        return errors
    if not ev and not (plan.get("evidence_none_reason") or "").strip():
        errors.append("evidence: the plan declares no evidence (and no evidence_none_reason)")
    ids = [e.get("id") for e in ev]
    if len(set(ids)) != len(ids) or not all(ids):
        errors.append("evidence: duplicate or missing ids")
    for e in ev:
        if e.get("kind") not in EVIDENCE_KINDS:
            errors.append(f"{e.get('id')}: evidence kind '{e.get('kind')}' is not one of {sorted(EVIDENCE_KINDS)}")
        if not e.get("ac"):
            errors.append(f"{e.get('id')}: evidence must name the acceptance criteria it proves")
        if e.get("kind") in ("screen", "flow") and not (e.get("front") and (e.get("route") or e.get("steps"))):
            errors.append(f"{e.get('id')}: a screen/flow evidence needs front and route or steps")
    screen_layers = set((cfg or {}).get("evidence", {}).get("screenLayers", []))
    touched_screens = sorted({s.get("layer") for s in slices if s.get("layer") in screen_layers})
    if touched_screens and not any(e.get("kind") in ("screen", "flow") for e in ev):
        errors.append(f"evidence: the plan changes {', '.join(touched_screens)} but declares no screen/flow evidence")
    return errors


def plan_gate(spec, plan, cfg=None):
    """Pure function: returns the gate report. See the module docstring for the rules."""
    errors = evidence_errors(plan, cfg)
    expected = {}
    for prefix, key, label in SPEC_KINDS:
        for i, item in enumerate(spec.get(key) or [], 1):
            expected[f"{prefix}{i}"] = (label, spec_item_text(prefix, item))
    questions = {q.get("id"): q for q in plan.get("open_questions") or []}
    assumptions = {x.get("id"): x for x in plan.get("assumptions") or []}
    if len(questions) != len(plan.get("open_questions") or []):
        errors.append("open_questions: duplicate or missing ids")
    if len(assumptions) != len(plan.get("assumptions") or []):
        errors.append("assumptions: duplicate or missing ids")
    for qid, q in questions.items():
        if len(q.get("options") or []) < 2:
            errors.append(f"{qid}: a question needs at least two options with their consequences")
        if not (q.get("draft") or "").strip():
            errors.append(f"{qid}: no draft text for the issue")

    seen = {}
    for it in plan.get("spec_items") or []:
        iid = it.get("id")
        if iid in seen:
            errors.append(f"{iid}: listed twice")
            continue
        seen[iid] = it
        if iid not in expected:
            errors.append(f"{iid}: not a spec item (expected one of {', '.join(expected) or 'none'})")
            continue
        d = it.get("disposition")
        if d not in DISPOSITIONS:
            errors.append(f"{iid}: disposition '{d}' is not one of {sorted(DISPOSITIONS)}")
            continue
        if not (it.get("reason") or "").strip():
            errors.append(f"{iid}: no reason given")
        if d == "settled" and not iid.startswith("C"):
            errors.append(f"{iid}: only a conflict with a winning source can be 'settled'; an open point is a question, an assumption, out of scope or blocked")
        if it.get("core") and d not in ("question", "blocked"):
            errors.append(f"{iid}: a core item cannot be '{d}'; it must be a question or blocked")
        if d == "question" and it.get("ref") not in questions:
            errors.append(f"{iid}: question ref '{it.get('ref')}' is not in open_questions")
        if d == "assumption" and it.get("ref") not in assumptions:
            errors.append(f"{iid}: assumption ref '{it.get('ref')}' is not in assumptions")
        if d == "blocked" and not (it.get("draft") or "").strip():
            errors.append(f"{iid}: blocked without a draft of what must be settled on the issue")
    for iid in expected:
        if iid not in seen:
            errors.append(f"{iid}: spec item not handled by the plan ({expected[iid][0]}: {expected[iid][1][:80]})")

    blocked = [it for it in seen.values() if it.get("disposition") == "blocked"]
    blocked_reason = (plan.get("blocked_reason") or "").strip()
    if blocked and not blocked_reason:
        errors.append("blocked items present but blocked_reason is empty")
    unanswered = [q for q in questions.values() if not ((q.get("answer") or "").strip() and q.get("answered_by") == "user")]

    if errors:
        status = "invalid"
    elif blocked_reason:
        status = "blocked"
    elif unanswered:
        status = "needs-answers"
    else:
        status = "ready"
    rows = []
    for iid, (label, text) in expected.items():
        it = seen.get(iid, {})
        rows.append({"id": iid, "kind": label, "text": text, "core": bool(it.get("core")),
                     "disposition": it.get("disposition", "MISSING"), "ref": it.get("ref", ""), "reason": it.get("reason", "")})
    return {"status": status, "errors": errors, "blockedReason": blocked_reason,
            "blocked": [{"id": b["id"], "draft": b.get("draft", "")} for b in blocked],
            "unanswered": [{"id": q["id"], "question": q.get("question", ""), "draft": q.get("draft", "")} for q in unanswered],
            "items": rows}


def md_cell(text, limit=160):
    t = " ".join(str(text).split()).replace("|", "\\|")
    return t if len(t) <= limit else t[: limit - 1] + "…"


def cmd_plan_gate(a):
    spec = read_json(os.path.join(a.ws, "spec.json"))
    plan = read_json(os.path.join(a.ws, "plan.json"))
    if spec is None or plan is None:
        sys.exit("plan-gate needs <ws>/spec.json and <ws>/plan.json")
    cfg, _ = load_config(a.config)
    rep = plan_gate(spec, plan, cfg)
    write_json(os.path.join(a.ws, "plan-gate.json"), rep)
    lines = ["| Id | Kind | Point | Core | Handled as | Ref | Why |", "|---|---|---|---|---|---|---|"]
    for r in rep["items"]:
        lines.append(f"| {r['id']} | {r['kind']} | {md_cell(r['text'])} | {'yes' if r['core'] else 'no'} | {r['disposition']} | {r['ref']} | {md_cell(r['reason'])} |")
    with open(os.path.join(a.ws, "spec-items.md"), "w", encoding="utf8") as f:
        f.write("\n".join(lines) + "\n")
    q_path = os.path.join(a.ws, "issue-questions.md")
    if rep["status"] in ("blocked", "needs-answers"):
        out = ["<!-- Drafts for the user to post on the issue. The harness never posts them. -->", ""]
        for b in rep["blocked"]:
            out += [f"### {b['id']}", "", b["draft"].strip(), ""]
        for q in rep["unanswered"]:
            out += [f"### {q['id']}", "", q["draft"].strip(), ""]
        with open(q_path, "w", encoding="utf8") as f:
            f.write("\n".join(out))
    elif os.path.exists(q_path):
        os.unlink(q_path)  # stale drafts from an earlier gate run would mislead
    print(json.dumps({k: rep[k] for k in ("status", "errors", "blockedReason")} |
                     {"unanswered": [q["id"] for q in rep["unanswered"]], "items": len(rep["items"])}, ensure_ascii=False, indent=2))
    sys.exit({"ready": 0, "invalid": 1}.get(rep["status"], 2))


# ---------------------------------------------------------------- attribution-check
AI_ATTRIBUTION = [
    re.compile(r"co-authored-by:[^\n]*(claude|anthropic)", re.I),
    re.compile(r"generated (with|by) \[?claude", re.I),
    re.compile(r"claude\.(com|ai)/(claude-)?code", re.I),
    re.compile(r"noreply@anthropic\.com", re.I),
    re.compile("\U0001F916"),  # robot emoji used by the default PR footer
]


def find_attribution(text):
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if any(rx.search(line) for rx in AI_ATTRIBUTION):
            hits.append({"line": n, "text": line.strip()[:200]})
    return hits


def cmd_attribution_check(a):
    cfg, _ = load_config(a.config)
    if cfg["git"].get("aiAttribution") is True:
        print(json.dumps({"status": "allowed", "note": "git.aiAttribution is true"}))
        sys.exit(0)
    report, missing = {}, []
    for name in ("commit-msg.txt", "pr-body.md"):
        path = os.path.join(a.ws, name)
        if not os.path.exists(path):
            missing.append(name)
            continue
        with open(path, encoding="utf8") as f:
            hits = find_attribution(f.read())
        if hits:
            report[name] = hits
    status = "found" if report else "missing" if missing else "clean"
    print(json.dumps({"status": status, "found": report, "missing": missing}, ensure_ascii=False, indent=2))
    sys.exit(1 if report else 2 if missing else 0)


# ---------------------------------------------------------------- swap (before/after screenshots)
def tree_of(commit):
    return run(["git", "rev-parse", f"{commit}^{{tree}}"]).strip()


def write_from(commit, path):
    """Writes <commit>:<path> to the working tree, bytes and mode exactly."""
    ls = run(["git", "ls-tree", commit, "--", path]).split()
    mode = ls[0] if ls else "100644"
    data = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, check=True).stdout
    if os.path.lexists(path):
        os.unlink(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if mode == "120000":
        os.symlink(data.decode(), path)
        return
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o755 if mode == "100755" else 0o644)


def touched(base_sha, snap):
    out = run(["git", "diff", "--no-renames", "--name-status", base_sha, snap]).splitlines()
    return [(l.split("\t", 1)[0][0], l.split("\t", 1)[1]) for l in out if l.strip()]


def cmd_swap(a):
    cfg, _ = load_config(a.config)
    base_sha = merge_base(a.base)
    entries = touched(base_sha, a.snapshot)
    state_path = os.path.join(a.ws, "evidence", "swap.json")
    snap_tree = tree_of(a.snapshot)
    if a.to == "base":
        current = tree_of(snapshot_commit())
        if current != snap_tree:
            diff = run(["git", "diff", "--name-only", a.snapshot, current]).split()
            print(json.dumps({"status": "refused", "reason": "working tree differs from the snapshot; take a new snapshot first",
                              "differs": diff[:30]}, indent=2))
            sys.exit(1)
        blockers = [p for _, p in entries for rx in cfg.get("evidence", {}).get("beforeBlockers", []) if re.search(rx, p)]
        if blockers:
            print(json.dumps({"status": "before-impossible", "blockers": sorted(set(blockers))}, indent=2))
            sys.exit(2)
        for st, p in entries:
            if st == "A":
                if os.path.lexists(p):
                    os.unlink(p)
            else:
                write_from(base_sha, p)
        paths = [p for _, p in entries]
        left = run(["git", "diff", "--name-only", base_sha, tree_of(snapshot_commit()), "--", *paths]).split() if paths else []
        write_json(state_path, {"state": "base", "snapshot": a.snapshot, "baseSha": base_sha, "paths": paths})
        print(json.dumps({"status": "base" if not left else "partial", "paths": len(paths), "notRestored": left}, indent=2))
        sys.exit(0 if not left else 1)
    for st, p in entries:
        if st == "D":
            if os.path.lexists(p):
                os.unlink(p)
        else:
            write_from(a.snapshot, p)
    current = tree_of(snapshot_commit())
    ok = current == snap_tree
    diff = [] if ok else run(["git", "diff", "--name-only", a.snapshot, current]).split()
    write_json(state_path, {"state": "snapshot" if ok else "MISMATCH", "snapshot": a.snapshot, "baseSha": base_sha,
                            "paths": [p for _, p in entries], "differs": diff})
    print(json.dumps({"status": "snapshot" if ok else "mismatch", "differs": diff[:30]}, indent=2))
    sys.exit(0 if ok else 1)


# ---------------------------------------------------------------- pr-body
LABELS = {"check": "Check", "result": "Result", "detail": "Detail", "pass": "PASS", "fail": "FAIL", "notRun": "Not run",
          "skip": "Skipped", "before": "Before", "after": "After", "notCaptured": "Not captured", "log": "Log",
          "uploadPending": "(image not attached yet)", "truncated": "last {n} characters",
          "noEvidence": "No screen or output evidence for this change.",
          "skipped": "Not applicable (no changed file in scope)"}
PLACEHOLDER_RX = re.compile(r"<[^<>\n]*[^\x00-\x7f][^<>\n]*>|<(?!/?(details|summary|br|img|sub|sup|kbd|b|i|code|pre|table|tr|td|th)\b)[a-z][^<>\n]* [^<>\n]*>", re.I)


def template_lines(cfg):
    t = cfg["git"].get("prBodyTemplate") or []
    return t if isinstance(t, list) else t.splitlines()


def check_summary(check_cfg, entry):
    tail = entry.get("outputTail") or ""
    rx = check_cfg.get("summaryRegex")
    if rx:
        m = re.findall(rx, tail)
        if m:
            last = m[-1]
            return (last if isinstance(last, str) else " ".join(last)).strip()
    lines = [l.strip() for l in tail.splitlines() if l.strip()]
    return (lines[-1][:120] if lines else entry.get("note", ""))


def fence(text):
    return text.replace("```", "``\u200b`")


def clean_log(text, cfg):
    """Drops configured noise lines and replaces local absolute paths (they name the user's machine and home)."""
    drops = [re.compile(rx) for rx in cfg.get("evidence", {}).get("logFilters", [])]
    lines = [l for l in text.splitlines() if not any(rx.search(l) for rx in drops)]
    out = "\n".join(lines)
    for path, label in ((os.getcwd(), "<repo>"), (os.path.expanduser("~"), "~")):
        if path and path != "/":
            out = out.replace(path, label)
    return out.strip("\n")


def render_checks(report, cfg, L):
    by_name = {c["name"]: c for c in cfg.get("checks", [])}
    rows = [f"| {L['check']} | {L['result']} | {L['detail']} |", "|---|---|---|"]
    logs = []
    skipped = [r["name"] for r in report["results"] if r["status"] == "skip"]
    for r in report["results"]:
        if r["status"] == "skip":
            continue
        status = {"pass": L["pass"], "fail": L["fail"], "not-run": L["notRun"], "skip": L["skip"]}[r["status"]]
        detail = check_summary(by_name.get(r["name"], {}), {**r, "outputTail": clean_log(r.get("outputTail") or "", cfg)}) \
            if r["status"] in ("pass", "fail") else r.get("note", "")
        rows.append(f"| {r['name']} | {status} | {md_cell(detail, 200)} |")
        if r.get("outputTail"):
            n = len(r["outputTail"])
            note = f" ({L['truncated'].format(n=n)})" if n >= OUTPUT_TAIL else ""
            logs += [f"<details><summary>{L['log']}: {r['name']}{note}</summary>", "", f"`{clean_log(r.get('cmd') or '', cfg)}`", "",
                     "```text", fence(clean_log(r["outputTail"], cfg)), "```", "</details>", ""]
    tail = [f"{L['skipped']}: {', '.join(skipped)}", ""] if skipped else []
    return "\n".join(rows + [""] + tail + logs).rstrip() + "\n"


def render_evidence(manifest, ws, uploads, local, allow_missing, L, none_reason=""):
    out, errors, pending = [], [], []
    if not manifest.get("items"):
        return (none_reason.strip() or L["noEvidence"]) + "\n", errors, pending

    def img(f):
        name = os.path.basename(f["path"])
        if local:
            return f"![{f.get('caption', name)}]({os.path.relpath(os.path.join(ws, f['path']), ws)})"
        url = uploads.get(name)
        if not url:
            pending.append(name)
            return L["uploadPending"] + f" `{name}`"
        if not re.match(r"^https://github\.com/user-attachments/(assets|files)/", url):
            errors.append(f"{name}: upload URL is not a GitHub attachment: {url[:80]}")
        return f"![{f.get('caption', name)}]({url})"

    for it in manifest.get("items", []):
        ac = f" ({', '.join(it['ac'])})" if it.get("ac") else ""
        out += [f"### {it['id']} {it.get('title', '')}{ac}", ""]
        if it.get("status") != "captured":
            if not (it.get("reason") or "").strip():
                errors.append(f"{it['id']}: not captured and no reason given")
            out += [f"{L['notCaptured']}: {it.get('reason', '')}", ""]
            continue
        files = it.get("files") or []
        for f in files:
            if not os.path.exists(os.path.join(ws, f["path"])):
                errors.append(f"{it['id']}: evidence file {f['path']} does not exist")
        imgs = [f for f in files if f.get("role") in ("before", "after")]
        before = [f for f in imgs if f["role"] == "before"]
        after = [f for f in imgs if f["role"] == "after"]
        if before and after:
            out += [f"| {L['before']} | {L['after']} |", "|---|---|"]
            for b, a_ in zip(before, after):
                out.append(f"| {img(b)} | {img(a_)} |")
            for extra in after[len(before):]:
                out.append(f"|  | {img(extra)} |")
            out.append("")
        else:
            for f in imgs:
                out += [img(f), ""]
        for f in files:
            if f.get("role") == "output" and os.path.exists(os.path.join(ws, f["path"])):
                with open(os.path.join(ws, f["path"]), encoding="utf8", errors="replace") as fh:
                    text = fh.read()
                cut = text[:6000]
                out += [f"<details><summary>{f.get('caption', os.path.basename(f['path']))}</summary>", "", "```text",
                        fence(cut.rstrip()), "```", "</details>", ""]
        if (it.get("note") or "").strip():
            out += [it["note"].strip(), ""]
    return "\n".join(out).rstrip() + "\n", errors, pending


def cmd_pr_body(a):
    cfg, _ = load_config(a.config)
    L = {**LABELS, **cfg.get("evidence", {}).get("labels", {})}
    draft_path = os.path.join(a.ws, "pr-body.md")
    checks_path = os.path.join(a.ws, f"round-{a.round}", "checks.json")
    if not os.path.exists(draft_path) or not os.path.exists(checks_path):
        sys.exit(f"pr-body needs {draft_path} and {checks_path}")
    draft = open(draft_path, encoding="utf8").read()
    report = read_json(checks_path)
    manifest = read_json(os.path.join(a.ws, "evidence", "manifest.json"))
    uploads = read_json(os.path.join(a.ws, "evidence", "uploads.json"), {})
    plan = read_json(os.path.join(a.ws, "plan.json"), {})
    state = read_json(os.path.join(a.ws, "state.json"), {})
    errors = []
    for ph in ("{{checks}}", "{{evidence}}"):
        if ph not in draft:
            errors.append(f"the draft must contain {ph}; the harness renders that section from real outputs")
    if manifest is None:
        if plan.get("evidence"):
            errors.append("plan.json declares evidence but evidence/manifest.json is missing")
        manifest = {"items": []}
    planned = {e.get("id") for e in plan.get("evidence") or []}
    got = {it.get("id") for it in manifest.get("items", [])}
    for missing in sorted(planned - got):
        errors.append(f"{missing}: planned evidence is not in the manifest (capture it, or list it as not captured with a reason)")
    ev_md, ev_errors, pending = render_evidence(manifest, a.ws, uploads, a.local, a.allow_missing_uploads, L,
                                                 plan.get("evidence_none_reason") or "")
    errors += ev_errors
    body = draft.replace("{{checks}}", render_checks(report, cfg, L)).replace("{{evidence}}", ev_md)

    for line in template_lines(cfg):
        if line.startswith("## ") and line.strip() not in [l.strip() for l in body.splitlines()]:
            errors.append(f"template heading missing: {line.strip()}")
        for m in PLACEHOLDER_RX.finditer(line):
            if m.group(0) in body:
                errors.append(f"template placeholder left in the body: {m.group(0)[:80]}")
    if "{{" in body:
        errors.append("an unrendered {{...}} placeholder is left in the body")
    issue = state.get("input", {}).get("issue")
    if issue and not re.search(rf"(close[sd]?|fix(e[sd])?|resolve[sd]?) #{issue}\b", body, re.I):
        errors.append(f"no closing reference to #{issue}")
    if a.stacked_pr and not re.search(rf"#{a.stacked_pr}\b", body):
        errors.append(f"stacked base: the body must name the base PR #{a.stacked_pr} it depends on")
    if cfg["git"].get("aiAttribution") is not True:
        errors += [f"AI attribution on line {h['line']}: {h['text']}" for h in find_attribution(body)]

    out_name = "pr-body.local.md" if a.local else "pr-body.final.md"
    with open(os.path.join(a.ws, out_name), "w", encoding="utf8") as f:
        f.write(body)
    status = "invalid" if errors else "upload-needed" if pending and not a.allow_missing_uploads else "ready"
    print(json.dumps({"status": status, "file": os.path.join(a.ws, out_name), "errors": errors, "pendingUploads": pending},
                     ensure_ascii=False, indent=2))
    sys.exit(1 if errors else 2 if status == "upload-needed" else 0)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--issue", type=int)
    g.add_argument("--prompt-file")
    p.add_argument("--slug")
    p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    for name in ("snapshot", "checks"):
        p = sub.add_parser(name)
        p.add_argument("--ws", required=True)
        p.add_argument("--base", required=True, help="base ref, e.g. origin/develop")
        p.add_argument("--round", type=int, required=True)
        p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p = sub.add_parser("plan-gate")
    p.add_argument("--ws", required=True)
    p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p = sub.add_parser("attribution-check")
    p.add_argument("--ws", required=True)
    p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p = sub.add_parser("swap")
    p.add_argument("--ws", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--to", required=True, choices=["base", "snapshot"])
    p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p = sub.add_parser("pr-body")
    p.add_argument("--ws", required=True)
    p.add_argument("--round", type=int, required=True, help="round whose checks.json is the final evidence")
    p.add_argument("--local", action="store_true", help="images as local paths (preview / local-only runs)")
    p.add_argument("--allow-missing-uploads", action="store_true")
    p.add_argument("--stacked-pr", type=int)
    p.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    a = ap.parse_args()
    {"init": cmd_init, "snapshot": cmd_snapshot, "checks": cmd_checks, "plan-gate": cmd_plan_gate,
     "attribution-check": cmd_attribution_check, "swap": cmd_swap, "pr-body": cmd_pr_body}[a.cmd](a)


if __name__ == "__main__":
    main()
