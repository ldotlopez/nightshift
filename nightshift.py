#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Night Shift: overnight multi-agent run over the open issues of a GitHub repo.

Reader -> Coordinator -> Architect -> Implementer <-> Reviewer (max. 2 fix rounds) -> PR

Usage:  nightshift.py owner/repo [--keep]
Cron:   0 2 * * *  /usr/bin/python3 /path/nightshift.py owner/repo >> ~/nightshift.log 2>&1
Needs:  `claude`, `gh` (authenticated) and `git` in PATH.

Works on a fresh clone inside a temporary directory that is removed at the end.
PRs are never merged: final review and merge are always human.

Agent prompts and PR text are intentionally in Spanish (the reviewer's language).
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

MAX_ROUNDS = 2  # Reviewer -> Implementer fix rounds
MODELS = {"reader": "haiku", "coordinator": "opus", "architect": "opus",
          "implementer": "sonnet", "reviewer": "opus"}
# Appended to every agent's system prompt: merging is always a human decision
RULES = ("Reglas no negociables: nunca hagas merge de una PR, nunca actives auto-merge, "
         "nunca apruebes una PR, nunca hagas push a la rama base ni cierres issues. "
         "La PR la crea el orquestador y la revisa y fusiona un humano.")
COSTS = {}  # accumulated cost per agent (USD)


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def run(cmd, cwd):
    """Run a command and return its stdout; abort the shift if it fails."""
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"✗ {' '.join(cmd[:3])}… failed:\n{out.stderr}")
    return out.stdout


def claude(workdir, agent, prompt, resume=None):
    """Run one agent in workdir. Returns (text, session_id)."""
    cmd = ["claude", "-p", prompt, "--model", MODELS[agent],
           "--output-format", "json", "--dangerously-skip-permissions",
           "--append-system-prompt", RULES]
    if resume:
        cmd += ["--resume", resume]
    log(f"→ {agent} ({MODELS[agent]}){' [resume]' if resume else ''}")
    data = json.loads(run(cmd, workdir))
    cost = data.get("total_cost_usd", 0)
    COSTS[agent] = COSTS.get(agent, 0) + cost
    log(f"← {agent}: {cost:.2f} USD")
    return data["result"], data["session_id"]


def extract_json(text):
    """Return the last JSON object found in a model answer."""
    match = re.findall(r"\{.*\}", text, re.S)
    if not match:
        sys.exit(f"✗ No JSON in answer:\n{text}")
    return json.loads(match[-1])


def details(summary, text):
    """Collapsible Markdown block for the PR body."""
    return f"<details>\n<summary>{summary}</summary>\n\n{text}\n\n</details>"


def preflight(repo, work):
    """Check every non-AI prerequisite before spending tokens. Returns the base branch.

    Clones the repo into work. Aborts with a clear message on the first failure.
    Issue and PR write access cannot be tested without side effects; push access can.
    """
    def check(name, cmd, cwd="/"):
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
        if out.returncode != 0:
            sys.exit(f"✗ Preflight failed: {name}\n{out.stderr.strip()}")
        log(f"✓ {name}")
        return out.stdout

    check("claude CLI available", ["claude", "--version"])
    base = json.loads(check("repo readable", ["gh", "repo", "view", repo, "--json",
                                              "defaultBranchRef"]))["defaultBranchRef"]["name"]
    check("issues readable", ["gh", "issue", "list", "-R", repo, "--limit", "1"])
    check("repo cloned", ["gh", "repo", "clone", repo, work, "--", "--quiet"])
    # --dry-run still asks GitHub for push access (receive-pack handshake) but writes nothing
    check("push access (git push --dry-run)",
          ["git", "push", "--dry-run", "origin", "HEAD:refs/heads/nightshift/preflight"], work)
    return base


def run_shift(repo, work, check_only=False):
    git = lambda *a: run(["git", *a], work)
    log(f"Preflight for {repo}")
    base = preflight(repo, work)
    if check_only:
        return log("Preflight OK, nothing else to do (--check).")
    base_sha = git("rev-parse", "HEAD").strip()

    # 1. Reader: open issues as compact JSON Lines
    issues, _ = claude(work, "reader", f"""Ejecuta `gh issue list -R {repo} --state open --limit 100 \
--json number,title,labels,body`. Devuelve SOLO JSON Lines, una issue por línea:
{{"n":número,"t":"título","l":["etiquetas"],"d":[números de issues de las que depende],"s":"resumen ≤30 palabras"}}""")
    if not issues.strip():
        return log("No open issues.")
    log(f"Issues:\n{issues}")

    # 2. Coordinator: pick tonight's task
    choice, coord_sid = claude(work, "coordinator", f"""Eres el Coordinador. Issues abiertas:
{issues}
Elige UNA tarea para esta noche (puede agrupar varias issues si dependen entre sí).
Responde con JSON: {{"issues":[números],"titulo":"...","objetivo":"descripción clara"}}""")
    task = extract_json(choice)
    task_json = json.dumps(task, ensure_ascii=False)
    branch = f"nightshift/issue-{'-'.join(map(str, task['issues']))}"
    log(f"Task: {task['titulo']} → {branch}")
    git("checkout", "-b", branch)

    # 3. Architect: concrete plan
    plan, _ = claude(work, "architect", f"""Eres el Arquitecto. Lee el código y escribe un plan de \
implementación muy concreto (archivos, funciones, pasos, tests) para:
{task_json}
No modifiques nada. Devuelve solo el plan.""")

    # 4. Implementer (session kept for later fix rounds)
    _, impl_sid = claude(work, "implementer", f"""Eres el Implementador. Ejecuta este plan en la \
rama actual y haz commit de los cambios:
{plan}""")

    # 5. Reviewer <-> Implementer loop. The Reviewer always starts from a fresh context.
    history = []  # (round, approved, report)
    for rnd in range(MAX_ROUNDS + 1):
        text, _ = claude(work, "reviewer", f"""Eres el Revisor. Evalúa de forma independiente los \
cambios de `git diff {base}...HEAD` frente al objetivo:
{task_json}
Ejecuta los tests si existen. Responde con JSON:
{{"aprobado":true|false,"informe":"valoración global",
 "comentarios":[{{"path":"ruta/del/archivo","line":número,"body":"problema concreto y cómo arreglarlo"}}]}}
Cada comentario va anclado a una línea que aparezca en el diff (número de línea en la versión \
nueva del archivo). Si no hay nada que señalar en una línea concreta, deja la lista vacía.""")
        review = extract_json(text)
        review.setdefault("comentarios", [])
        history.append((rnd, review["aprobado"], review["informe"]))
        log(f"Review {rnd}: {'APPROVED' if review['aprobado'] else 'REJECTED'} "
            f"({len(review['comentarios'])} inline comment(s))")
        if review["aprobado"] or rnd == MAX_ROUNDS:
            break
        notes = "\n".join(f"- {c['path']}:{c['line']}: {c['body']}" for c in review["comentarios"])
        _, impl_sid = claude(work, "implementer", f"""El Revisor ha encontrado problemas. \
Corrígelos y haz commit:
{review['informe']}
{notes}""", resume=impl_sid)

    # 6. Coordinator writes the PR; the script opens it (draft if not approved). Never merged.
    approved = review["aprobado"]
    status = ("La implementación está aprobada" if approved else
              f"La implementación NO fue aprobada tras {MAX_ROUNDS} rondas de corrección; "
              "se abrirá como borrador. Explica con claridad qué queda pendiente")
    text, _ = claude(work, "coordinator", f"""{status} en la rama {branch}. Redacta la PR para el \
humano que la revisará por la mañana (no la crees tú). Responde con JSON: \
{{"titulo":"...","cuerpo":"..."}}. El cuerpo, en Markdown, debe incluir: qué se ha cambiado y \
por qué, decisiones tomadas, riesgos o dudas abiertas, y qué conviene revisar o probar a mano. \
Mira `git diff {base}...HEAD` y `git log {base}..HEAD`.
Último informe del Revisor: {review['informe']}""", resume=coord_sid)
    pr = extract_json(text)

    closes = "\n".join(f"Closes #{n}" for n in task["issues"])
    rounds = "\n\n".join(f"**Ronda {r}: {'✅ aprobado' if ok else '❌ rechazado'}**\n\n{rep}"
                         for r, ok, rep in history)
    costs = " · ".join(f"{a} {c:.2f}" for a, c in COSTS.items())
    banner = ("" if approved else
              f"> [!WARNING]\n> El Revisor **no aprobó** la implementación tras {MAX_ROUNDS} "
              "rondas de corrección. Sus notas están como comentarios en las líneas afectadas.")
    body = "\n\n".join(filter(None, [
        banner, pr["cuerpo"], closes,
        details(f"🔍 Revisión independiente ({len(history)} ronda(s), "
                f"{len(history) - 1} corrección(es))", rounds),
        details("📐 Plan del Arquitecto", plan),
        f"---\n🌙 Night Shift — coste: {sum(COSTS.values()):.2f} USD ({costs}). "
        "Pendiente de revisión humana, no fusionar automáticamente."]))

    git("push", "-u", "origin", branch)
    cmd = ["gh", "pr", "create", "-R", repo, "--base", base, "--head", branch,
           "--title", pr["titulo"], "--body", body]
    url = run(cmd + ([] if approved else ["--draft"]), work).strip()
    log(f"PR opened{'' if approved else ' as draft'}: {url}")
    if review["comentarios"]:
        post_review(repo, url, git("rev-parse", "HEAD").strip(), review)
    check_pr_open(repo, url)

    # Safeguard: the base branch must be untouched
    remote_sha = git("ls-remote", "origin", f"refs/heads/{base}").split()[0]
    if remote_sha != base_sha:
        sys.exit(f"✗ Branch {base} changed during the shift ({base_sha[:8]} → {remote_sha[:8]}). Check it.")
    log(f"Branch {base} untouched ({base_sha[:8]}).")


def post_review(repo, url, head_sha, review):
    """Post the Reviewer's notes anchored to diff lines (a COMMENT review).

    If GitHub rejects a line (outside the diff), post them as a plain PR comment instead.
    """
    number = url.rstrip("/").rsplit("/", 1)[-1]
    comments = [{"path": c["path"], "line": int(c["line"]), "side": "RIGHT", "body": c["body"]}
                for c in review["comentarios"]]
    payload = {"commit_id": head_sha, "event": "COMMENT", "comments": comments,
               "body": f"🔍 **Revisor (Night Shift)**: {review['informe']}"}
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{number}/reviews", "--input", "-"],
                         input=json.dumps(payload), capture_output=True, text=True)
    if out.returncode == 0:
        return log(f"Review posted with {len(comments)} inline comment(s).")
    log(f"⚠ GitHub rejected the inline comments ({out.stderr.strip()[:200]}); "
        "posting them as a plain comment.")
    notes = "\n".join(f"- `{c['path']}:{c['line']}` — {c['body']}" for c in comments)
    run(["gh", "pr", "comment", url, "-R", repo, "--body",
         f"{payload['body']}\n\n{notes}"], "/")


def check_pr_open(repo, url):
    """Ensure the PR is still open with auto-merge off; disable auto-merge if someone enabled it."""
    info = json.loads(run(["gh", "pr", "view", url, "-R", repo, "--json",
                           "state,autoMergeRequest"], "/"))
    if info["state"] != "OPEN":
        sys.exit(f"✗ PR {url} is {info['state']}, it should be open.")
    if info["autoMergeRequest"]:
        run(["gh", "pr", "merge", url, "-R", repo, "--disable-auto"], "/")
        log("⚠ Auto-merge was enabled on the PR; disabled.")
    log("PR open, auto-merge off, waiting for human review.")


def main():
    ap = argparse.ArgumentParser(description="Night Shift: overnight multi-agent run over GitHub issues")
    ap.add_argument("repo", help="GitHub owner/repo")
    ap.add_argument("--keep", action="store_true", help="keep the temporary directory")
    ap.add_argument("--check", action="store_true",
                    help="only run the preflight checks (no AI, no tokens spent)")
    args = ap.parse_args()

    # mkdtemp + rmtree instead of TemporaryDirectory(delete=...), which needs Python 3.12
    tmp = tempfile.mkdtemp(prefix="nightshift-")
    ok = False
    try:
        log(f"Start — {args.repo}")
        run_shift(args.repo, f"{tmp}/repo", check_only=args.check)
        ok = True
        log("Done.")
    finally:
        # On failure keep the work so it can be recovered (e.g. docker cp from a stopped container)
        if args.keep or not ok:
            log(f"Keeping {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
