#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Night Shift: overnight multi-agent run over the open issues of a GitHub repo.

Reader -> Coordinator -> Architect -> Implementer <-> Reviewer (max. 2 fix rounds) -> PR

Usage:  nightshift.py owner/repo [--gh-token-file FILE] [--check] [--keep] [-v]
Cron:   0 2 * * *  /usr/bin/python3 /path/nightshift.py owner/repo \
            --gh-token-file ~/.config/nightshift/repo.token 2>&1 | logger -t nightshift
Logs go to stderr; stdout only gets the PR URL (nothing if no PR was opened).
Needs:  `claude`, `gh` and `git` in PATH, and a GitHub token for that repo: a file passed
        with --gh-token-file (or $GH_TOKEN_FILE), or $GH_TOKEN.

Works on a fresh clone inside a temporary directory that is removed at the end.
PRs are never merged: final review and merge are always human.

Agent prompts and PR text are intentionally in Spanish (the reviewer's language).
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile

MAX_ROUNDS = 2  # Reviewer -> Implementer fix rounds
MODELS = {
    "reader": "haiku",
    "coordinator": "opus",
    "architect": "opus",
    "implementer": "sonnet",
    "reviewer": "opus",
}


class Prompts:
    """Agent prompts (Spanish on purpose: the human reviewer's language)."""

    # Appended to every agent's system prompt: merging is always a human decision
    RULES = (
        "Reglas no negociables: nunca hagas merge de una PR, nunca actives auto-merge, "
        "nunca apruebes una PR, nunca hagas push a la rama base ni cierres issues. "
        "La PR la crea el orquestador y la revisa y fusiona un humano."
    )
    READER = """Ejecuta `gh issue list -R {repo} --state open --limit 100 \
--json number,title,labels,body`. Devuelve SOLO JSON Lines, una issue por línea:
{{"n":número,"t":"título","l":["etiquetas"],"d":[números de issues de las que depende],"s":"resumen ≤30 palabras"}}"""
    COORDINATOR_PICK = """Eres el Coordinador. Issues abiertas:
{issues}
Elige UNA tarea para esta noche (puede agrupar varias issues si dependen entre sí).
Responde con JSON: {{"issues":[números],"titulo":"...","objetivo":"descripción clara"}}"""
    ARCHITECT = """Eres el Arquitecto. Lee el código y escribe un plan de \
implementación muy concreto (archivos, funciones, pasos, tests) para:
{task}
No modifiques nada. Devuelve solo el plan."""
    IMPLEMENTER = """Eres el Implementador. Ejecuta este plan en la \
rama actual y haz commit de los cambios:
{plan}"""
    REVIEWER = """Eres el Revisor. Evalúa de forma independiente los \
cambios de `git diff {base}...HEAD` frente al objetivo:
{task}
Ejecuta los tests si existen. Responde con JSON:
{{"aprobado":true|false,"informe":"valoración global",
 "comentarios":[{{"path":"ruta/del/archivo","line":número,"body":"problema concreto y cómo arreglarlo"}}]}}
Cada comentario va anclado a una línea que aparezca en el diff (número de línea en la versión \
nueva del archivo). Si no hay nada que señalar en una línea concreta, deja la lista vacía."""
    IMPLEMENTER_FIX = """El Revisor ha encontrado problemas. \
Corrígelos y haz commit:
{report}
{notes}"""
    FIX_NOTE = "- {path}:{line}: {body}"
    STATUS_APPROVED = "La implementación está aprobada"
    STATUS_REJECTED = (
        "La implementación NO fue aprobada tras {max_rounds} rondas de corrección; "
        "se abrirá como borrador. Explica con claridad qué queda pendiente"
    )
    COORDINATOR_PR = """{status} en la rama {branch}. Redacta la PR para el \
humano que la revisará por la mañana (no la crees tú). Responde con JSON: \
{{"titulo":"...","cuerpo":"..."}}. El cuerpo, en Markdown, debe incluir: qué se ha cambiado y \
por qué, decisiones tomadas, riesgos o dudas abiertas, y qué conviene revisar o probar a mano. \
Mira `git diff {base}...HEAD` y `git log {base}..HEAD`.
Último informe del Revisor: {report}"""


class PRText:
    """Pull request body and comment texts (Spanish)."""

    CLOSES = "Closes #{n}"
    ROUND = "**Ronda {r}: {verdict}**\n\n{report}"
    ROUND_APPROVED = "✅ aprobado"
    ROUND_REJECTED = "❌ rechazado"
    DRAFT_BANNER = (
        "> [!WARNING]\n> El Revisor **no aprobó** la implementación tras {max_rounds} "
        "rondas de corrección. Sus notas están como comentarios en las líneas afectadas."
    )
    DETAILS = "<details>\n<summary>{summary}</summary>\n\n{text}\n\n</details>"
    REVIEW_SUMMARY = "🔍 Revisión independiente ({rounds} ronda(s), {fixes} corrección(es))"
    PLAN_SUMMARY = "📐 Plan del Arquitecto"
    FOOTER = (
        "---\n🌙 Night Shift — coste: {total:.2f} USD ({costs}). "
        "Pendiente de revisión humana, no fusionar automáticamente."
    )
    REVIEW_BODY = "🔍 **Revisor (Night Shift)**: {report}"
    REVIEW_NOTE = "- `{path}:{line}` — {body}"


class Messages:
    """Log, CLI and error messages (English)."""

    CLI_DESCRIPTION = "Night Shift: overnight multi-agent run over GitHub issues"
    CLI_REPO = "GitHub owner/repo"
    CLI_KEEP = "keep the temporary directory"
    CLI_VERBOSE = "debug logging (e.g. the issue list)"
    CLI_CHECK = "only run the preflight checks (no AI, no tokens spent)"
    CLI_TOKEN_FILE = (
        "file with the GitHub token for this repo (default: $GH_TOKEN_FILE; "
        "falls back to $GH_TOKEN)"
    )
    START = "Start — {repo}"  # CI smoke test greps this exact text
    DONE = "Done."
    KEEPING = "Keeping {tmp}"
    CMD_FAILED = "✗ {cmd}… failed:\n{stderr}"
    NO_JSON = "✗ No JSON in answer:\n{text}"
    AGENT_START = "→ {agent} ({model}){resume}"
    RESUME_TAG = " [resume]"
    AGENT_DONE = "← {agent}: {cost:.2f} USD"
    PREFLIGHT = "Preflight for {repo}"
    PREFLIGHT_OK = "✓ {name}"
    PREFLIGHT_FAILED = "✗ Preflight failed: {name}\n{stderr}"
    PREFLIGHT_DONE = "Preflight OK, nothing else to do (--check)."
    TOKEN_FROM_FILE = "file {path}"
    TOKEN_FROM_ENV = "$GH_TOKEN"
    TOKEN_MISSING = "no token: pass --gh-token-file FILE (or set GH_TOKEN_FILE or GH_TOKEN)"
    TOKEN_EMPTY = "{path} is empty"
    TOKEN_PERMS = "⚠ {path} is readable by other users (mode {mode:o}); chmod 600 it"
    CHECK_TOKEN = "GitHub token ({source})"
    CHECK_CLAUDE = "claude CLI available"
    CHECK_REPO = "repo readable"
    CHECK_ISSUES = "issues readable"
    CHECK_CLONE = "repo cloned"
    CHECK_PUSH = "push access (git push --dry-run)"
    NO_ISSUES = "No open issues."
    ISSUES = "Issues:\n{issues}"
    TASK = "Task: {title} → {branch}"
    REVIEW = "Review {rnd}: {verdict} ({n} inline comment(s))"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PR_OPENED = "PR opened{draft}: {url}"
    DRAFT_TAG = " as draft"
    REVIEW_POSTED = "Review posted with {n} inline comment(s)."
    REVIEW_FALLBACK = (
        "⚠ GitHub rejected the inline comments ({error}); posting them as a plain comment."
    )
    PR_NOT_OPEN = "✗ PR {url} is {state}, it should be open."
    AUTOMERGE_DISABLED = "⚠ Auto-merge was enabled on the PR; disabled."
    PR_WAITING = "PR open, auto-merge off, waiting for human review."
    BASE_CHANGED = "✗ Branch {base} changed during the shift ({old} → {new}). Check it."
    BASE_UNTOUCHED = "Branch {base} untouched ({sha})."


LOG_FORMAT = "[%(asctime)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
COSTS = {}  # accumulated cost per agent (USD)


log = logging.getLogger("nightshift")


def setup_logging(verbose):
    """Log to stderr; stdout is reserved for the PR URL."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
    log.addHandler(handler)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)


def run(cmd, cwd):
    """Run a command and return its stdout; abort the shift if it fails."""
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(Messages.CMD_FAILED.format(cmd=" ".join(cmd[:3]), stderr=out.stderr))
    return out.stdout


def claude(workdir, agent, prompt, resume=None):
    """Run one agent in workdir. Returns (text, session_id)."""
    cmd = [
        "claude",
        "-p",
        prompt,
        "--model",
        MODELS[agent],
        "--output-format",
        "json",
        "--dangerously-skip-permissions",
        "--append-system-prompt",
        Prompts.RULES,
    ]
    if resume:
        cmd += ["--resume", resume]
    log.info(
        Messages.AGENT_START.format(
            agent=agent, model=MODELS[agent], resume=Messages.RESUME_TAG if resume else ""
        )
    )
    data = json.loads(run(cmd, workdir))
    cost = data.get("total_cost_usd", 0)
    COSTS[agent] = COSTS.get(agent, 0) + cost
    log.info(Messages.AGENT_DONE.format(agent=agent, cost=cost))
    return data["result"], data["session_id"]


def extract_json(text):
    """Return the last JSON object found in a model answer."""
    match = re.findall(r"\{.*\}", text, re.S)
    if not match:
        sys.exit(Messages.NO_JSON.format(text=text))
    return json.loads(match[-1])


def details(summary, text):
    """Collapsible Markdown block for the PR body."""
    return PRText.DETAILS.format(summary=summary, text=text)


def load_gh_token(token_file):
    """Make the repo's GitHub token available to gh and git. Returns where it came from.

    The token goes to $GH_TOKEN of this process (inherited by gh, git and the agents) and
    git uses gh as credential helper through GIT_CONFIG_* env vars: no file is written.
    """
    if token_file:
        try:
            token = open(token_file, encoding="utf-8").read().strip()
            mode = os.stat(token_file).st_mode & 0o777
        except OSError as e:
            sys.exit(
                Messages.PREFLIGHT_FAILED.format(
                    name=Messages.CHECK_TOKEN.format(source=token_file),
                    stderr=f"{token_file}: {e.strerror}",
                )
            )
        if not token:
            sys.exit(
                Messages.PREFLIGHT_FAILED.format(
                    name=Messages.CHECK_TOKEN.format(source=token_file),
                    stderr=Messages.TOKEN_EMPTY.format(path=token_file),
                )
            )
        if mode & 0o077:
            log.warning(Messages.TOKEN_PERMS.format(path=token_file, mode=mode))
        os.environ["GH_TOKEN"] = token
        source = Messages.TOKEN_FROM_FILE.format(path=token_file)
    elif os.environ.get("GH_TOKEN"):
        source = Messages.TOKEN_FROM_ENV
    else:
        sys.exit(
            Messages.PREFLIGHT_FAILED.format(
                name=Messages.CHECK_TOKEN.format(source="?"), stderr=Messages.TOKEN_MISSING
            )
        )

    # Equivalent to `gh auth setup-git`, scoped to this process instead of ~/.gitconfig
    n = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    for i, value in enumerate(["", "!gh auth git-credential"], start=n):
        os.environ[f"GIT_CONFIG_KEY_{i}"] = "credential.https://github.com.helper"
        os.environ[f"GIT_CONFIG_VALUE_{i}"] = value
    os.environ["GIT_CONFIG_COUNT"] = str(n + 2)

    log.info(Messages.PREFLIGHT_OK.format(name=Messages.CHECK_TOKEN.format(source=source)))
    return source


def preflight(repo, work, token_file=None):
    """Check every non-AI prerequisite before spending tokens. Returns the base branch.

    Loads the GitHub token, clones the repo into work. Aborts with a clear message on the
    first failure. Issue and PR write access cannot be tested without side effects; push
    access can.
    """

    def check(name, cmd, cwd="/"):
        try:
            out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
        except FileNotFoundError as e:  # missing binary: clear message, no traceback
            sys.exit(Messages.PREFLIGHT_FAILED.format(name=name, stderr=e))
        if out.returncode != 0:
            sys.exit(Messages.PREFLIGHT_FAILED.format(name=name, stderr=out.stderr.strip()))
        log.info(Messages.PREFLIGHT_OK.format(name=name))
        return out.stdout

    load_gh_token(token_file)
    check(Messages.CHECK_CLAUDE, ["claude", "--version"])
    repo_info = check(
        Messages.CHECK_REPO, ["gh", "repo", "view", repo, "--json", "defaultBranchRef"]
    )
    base = json.loads(repo_info)["defaultBranchRef"]["name"]
    check(Messages.CHECK_ISSUES, ["gh", "issue", "list", "-R", repo, "--limit", "1"])
    check(Messages.CHECK_CLONE, ["gh", "repo", "clone", repo, work, "--", "--quiet"])
    # --dry-run still asks GitHub for push access (receive-pack handshake) but writes nothing
    push = ["git", "push", "--dry-run", "origin", "HEAD:refs/heads/nightshift/preflight"]
    check(Messages.CHECK_PUSH, push, work)
    return base


def run_shift(repo, work, check_only=False, token_file=None):
    def git(*a):
        return run(["git", *a], work)

    log.info(Messages.PREFLIGHT.format(repo=repo))
    base = preflight(repo, work, token_file)
    if check_only:
        log.info(Messages.PREFLIGHT_DONE)
        return None
    base_sha = git("rev-parse", "HEAD").strip()

    # 1. Reader: open issues as compact JSON Lines
    issues, _ = claude(work, "reader", Prompts.READER.format(repo=repo))
    if not issues.strip():
        log.info(Messages.NO_ISSUES)
        return None
    log.debug(Messages.ISSUES.format(issues=issues))

    # 2. Coordinator: pick tonight's task
    choice, coord_sid = claude(work, "coordinator", Prompts.COORDINATOR_PICK.format(issues=issues))
    task = extract_json(choice)
    task_json = json.dumps(task, ensure_ascii=False)
    branch = f"nightshift/issue-{'-'.join(map(str, task['issues']))}"
    log.info(Messages.TASK.format(title=task["titulo"], branch=branch))
    git("checkout", "-b", branch)

    # 3. Architect: concrete plan
    plan, _ = claude(work, "architect", Prompts.ARCHITECT.format(task=task_json))

    # 4. Implementer (session kept for later fix rounds)
    _, impl_sid = claude(work, "implementer", Prompts.IMPLEMENTER.format(plan=plan))

    # 5. Reviewer <-> Implementer loop. The Reviewer always starts from a fresh context.
    history = []  # (round, approved, report)
    for rnd in range(MAX_ROUNDS + 1):
        text, _ = claude(work, "reviewer", Prompts.REVIEWER.format(base=base, task=task_json))
        review = extract_json(text)
        review.setdefault("comentarios", [])
        history.append((rnd, review["aprobado"], review["informe"]))
        log.info(
            Messages.REVIEW.format(
                rnd=rnd,
                verdict=Messages.APPROVED if review["aprobado"] else Messages.REJECTED,
                n=len(review["comentarios"]),
            )
        )
        if review["aprobado"] or rnd == MAX_ROUNDS:
            break
        notes = "\n".join(
            Prompts.FIX_NOTE.format(path=c["path"], line=c["line"], body=c["body"])
            for c in review["comentarios"]
        )
        _, impl_sid = claude(
            work,
            "implementer",
            Prompts.IMPLEMENTER_FIX.format(report=review["informe"], notes=notes),
            resume=impl_sid,
        )

    # 6. Coordinator writes the PR; the script opens it (draft if not approved). Never merged.
    approved = review["aprobado"]
    status = (
        Prompts.STATUS_APPROVED
        if approved
        else Prompts.STATUS_REJECTED.format(max_rounds=MAX_ROUNDS)
    )
    text, _ = claude(
        work,
        "coordinator",
        Prompts.COORDINATOR_PR.format(
            status=status, branch=branch, base=base, report=review["informe"]
        ),
        resume=coord_sid,
    )
    pr = extract_json(text)

    closes = "\n".join(PRText.CLOSES.format(n=n) for n in task["issues"])
    rounds = "\n\n".join(
        PRText.ROUND.format(
            r=r, report=rep, verdict=PRText.ROUND_APPROVED if ok else PRText.ROUND_REJECTED
        )
        for r, ok, rep in history
    )
    costs = " · ".join(f"{a} {c:.2f}" for a, c in COSTS.items())
    banner = "" if approved else PRText.DRAFT_BANNER.format(max_rounds=MAX_ROUNDS)
    body = "\n\n".join(
        filter(
            None,
            [
                banner,
                pr["cuerpo"],
                closes,
                details(
                    PRText.REVIEW_SUMMARY.format(rounds=len(history), fixes=len(history) - 1),
                    rounds,
                ),
                details(PRText.PLAN_SUMMARY, plan),
                PRText.FOOTER.format(total=sum(COSTS.values()), costs=costs),
            ],
        )
    )

    git("push", "-u", "origin", branch)
    cmd = [
        "gh",
        "pr",
        "create",
        "-R",
        repo,
        "--base",
        base,
        "--head",
        branch,
        "--title",
        pr["titulo"],
        "--body",
        body,
    ]
    url = run(cmd + ([] if approved else ["--draft"]), work).strip()
    log.info(Messages.PR_OPENED.format(draft="" if approved else Messages.DRAFT_TAG, url=url))
    if review["comentarios"]:
        post_review(repo, url, git("rev-parse", "HEAD").strip(), review)
    check_pr_open(repo, url)

    # Safeguard: the base branch must be untouched
    remote_sha = git("ls-remote", "origin", f"refs/heads/{base}").split()[0]
    if remote_sha != base_sha:
        sys.exit(Messages.BASE_CHANGED.format(base=base, old=base_sha[:8], new=remote_sha[:8]))
    log.info(Messages.BASE_UNTOUCHED.format(base=base, sha=base_sha[:8]))
    return url


def post_review(repo, url, head_sha, review):
    """Post the Reviewer's notes anchored to diff lines (a COMMENT review).

    If GitHub rejects a line (outside the diff), post them as a plain PR comment instead.
    """
    number = url.rstrip("/").rsplit("/", 1)[-1]
    comments = [
        {"path": c["path"], "line": int(c["line"]), "side": "RIGHT", "body": c["body"]}
        for c in review["comentarios"]
    ]
    payload = {
        "commit_id": head_sha,
        "event": "COMMENT",
        "comments": comments,
        "body": PRText.REVIEW_BODY.format(report=review["informe"]),
    }
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/pulls/{number}/reviews", "--input", "-"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    if out.returncode == 0:
        return log.info(Messages.REVIEW_POSTED.format(n=len(comments)))
    log.warning(Messages.REVIEW_FALLBACK.format(error=out.stderr.strip()[:200]))
    notes = "\n".join(
        PRText.REVIEW_NOTE.format(path=c["path"], line=c["line"], body=c["body"]) for c in comments
    )
    run(["gh", "pr", "comment", url, "-R", repo, "--body", f"{payload['body']}\n\n{notes}"], "/")


def check_pr_open(repo, url):
    """Ensure the PR is still open with auto-merge off; disable auto-merge if someone enabled it."""
    info = json.loads(
        run(["gh", "pr", "view", url, "-R", repo, "--json", "state,autoMergeRequest"], "/")
    )
    if info["state"] != "OPEN":
        sys.exit(Messages.PR_NOT_OPEN.format(url=url, state=info["state"]))
    if info["autoMergeRequest"]:
        run(["gh", "pr", "merge", url, "-R", repo, "--disable-auto"], "/")
        log.warning(Messages.AUTOMERGE_DISABLED)
    log.info(Messages.PR_WAITING)


def main():
    ap = argparse.ArgumentParser(description=Messages.CLI_DESCRIPTION)
    ap.add_argument("repo", help=Messages.CLI_REPO)
    ap.add_argument("--keep", action="store_true", help=Messages.CLI_KEEP)
    ap.add_argument("-v", "--verbose", action="store_true", help=Messages.CLI_VERBOSE)
    ap.add_argument("--check", action="store_true", help=Messages.CLI_CHECK)
    ap.add_argument(
        "--gh-token-file",
        metavar="FILE",
        default=os.environ.get("GH_TOKEN_FILE"),
        help=Messages.CLI_TOKEN_FILE,
    )
    args = ap.parse_args()
    setup_logging(args.verbose)

    # mkdtemp + rmtree instead of TemporaryDirectory(delete=...), which needs Python 3.12
    tmp = tempfile.mkdtemp(prefix="nightshift-")
    ok = False
    try:
        log.info(Messages.START.format(repo=args.repo))
        url = run_shift(
            args.repo, f"{tmp}/repo", check_only=args.check, token_file=args.gh_token_file
        )
        ok = True
        log.info(Messages.DONE)
        if url:
            print(url, flush=True)  # the only stdout output
    finally:
        # On failure keep the work so it can be recovered (e.g. docker cp from a stopped container)
        if args.keep or not ok:
            log.info(Messages.KEEPING.format(tmp=tmp))
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
