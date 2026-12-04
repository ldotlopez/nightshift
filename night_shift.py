#!/usr/bin/env python3
"""Prueba de concepto: flujo nocturno multiagente sobre un repo de GitHub.

Lector -> Coordinador -> Arquitecto -> Implementador <-> Revisor (máx. 2 rondas) -> Coordinador (PR)

Uso:   night_shift.py owner/repo
Cron:  0 2 * * *  /usr/bin/python3 /ruta/night_shift.py owner/repo >> ~/night-shift.log 2>&1
Requisitos: `claude`, `gh` y `git` en el PATH, `gh` autenticado.
Trabaja en un clon nuevo dentro de un directorio temporal que se borra al terminar.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime

MAX_ROUNDS = 2
MODELS = {"lector": "haiku", "coordinador": "opus", "arquitecto": "opus",
          "implementador": "sonnet", "revisor": "opus"}
# Reglas comunes a todos los agentes: la revisión final y el merge son humanos
RULES = ("Reglas no negociables: nunca hagas merge de una PR, nunca actives auto-merge, "
         "nunca apruebes una PR, nunca hagas push a la rama base ni cierres issues. "
         "La PR la crea el orquestador y la revisa y fusiona un humano.")
COSTS = {}  # coste acumulado por agente (USD)


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def run(cmd, cwd):
    """Ejecuta un comando y devuelve stdout; aborta si falla."""
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"✗ {' '.join(cmd[:3])}… falló:\n{out.stderr}")
    return out.stdout


def claude(workdir, agent, prompt, resume=None):
    """Lanza un agente en workdir. Devuelve (texto, session_id)."""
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


def details(summary, text):
    """Bloque plegable de Markdown para el cuerpo de la PR."""
    return f"<details>\n<summary>{summary}</summary>\n\n{text}\n\n</details>"


def extract_json(text):
    """Saca el último bloque JSON de la respuesta del modelo."""
    match = re.findall(r"\{.*\}", text, re.S)
    if not match:
        sys.exit(f"✗ No hay JSON en la respuesta:\n{text}")
    return json.loads(match[-1])


def run_shift(repo, work):
    git = lambda *a: run(["git", *a], work)
    base = json.loads(run(["gh", "repo", "view", repo, "--json", "defaultBranchRef"], "/")
                      )["defaultBranchRef"]["name"]
    log(f"Clonando {repo} (rama {base}) en {work}")
    run(["gh", "repo", "clone", repo, work, "--", "--quiet"], "/")
    base_sha = git("rev-parse", "HEAD").strip()

    # 1. Lector: issues abiertas en JSON Lines compacto
    issues, _ = claude(work, "lector", f"""Ejecuta `gh issue list -R {repo} --state open --limit 100 \
--json number,title,labels,body`. Devuelve SOLO JSON Lines, una issue por línea:
{{"n":número,"t":"título","l":["etiquetas"],"d":[números de issues de las que depende],"s":"resumen ≤30 palabras"}}""")
    if not issues.strip():
        return log("No hay issues abiertas.")
    log(f"Issues:\n{issues}")

    # 2. Coordinador: elige tarea
    choice, coord_sid = claude(work, "coordinador", f"""Eres el Coordinador. Issues abiertas:
{issues}
Elige UNA tarea para esta noche (puede agrupar varias issues si dependen entre sí).
Responde con JSON: {{"issues":[números],"titulo":"...","objetivo":"descripción clara"}}""")
    task = extract_json(choice)
    task_json = json.dumps(task, ensure_ascii=False)
    branch = f"night-shift/issue-{'-'.join(map(str, task['issues']))}"
    log(f"Tarea: {task['titulo']} → {branch}")
    git("checkout", "-b", branch)

    # 3. Arquitecto: plan concreto
    plan, _ = claude(work, "arquitecto", f"""Eres el Arquitecto. Lee el código y escribe un plan de \
implementación muy concreto (archivos, funciones, pasos, tests) para:
{task_json}
No modifiques nada. Devuelve solo el plan.""")

    # 4. Implementador
    _, impl_sid = claude(work, "implementador", f"""Eres el Implementador. Ejecuta este plan en la \
rama actual y haz commit de los cambios:
{plan}""")

    # 5. Bucle Revisor <-> Implementador
    history = []  # (ronda, aprobado, informe)
    for rnd in range(MAX_ROUNDS + 1):
        text, _ = claude(work, "revisor", f"""Eres el Revisor. Evalúa de forma independiente los \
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
        log(f"Revisión {rnd}: {'APROBADO' if review['aprobado'] else 'RECHAZADO'} "
            f"({len(review['comentarios'])} comentario(s) en línea)")
        if review["aprobado"] or rnd == MAX_ROUNDS:
            break
        notes = "\n".join(f"- {c['path']}:{c['line']}: {c['body']}" for c in review["comentarios"])
        _, impl_sid = claude(work, "implementador", f"""El Revisor ha encontrado problemas. \
Corrígelos y haz commit:
{review['informe']}
{notes}""", resume=impl_sid)

    # 6. Coordinador redacta la PR; el script la crea (borrador si no se aprobó) y nunca se fusiona
    approved = review["aprobado"]
    status = ("La implementación está aprobada" if approved else
              f"La implementación NO fue aprobada tras {MAX_ROUNDS} rondas de corrección; "
              "se abrirá como borrador. Explica con claridad qué queda pendiente")
    text, _ = claude(work, "coordinador", f"""{status} en la rama {branch}. Redacta la PR para el \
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
    log(f"PR {'creada' if approved else 'creada como borrador'}: {url}")
    if review["comentarios"]:
        post_review(repo, url, git("rev-parse", "HEAD").strip(), review)
    check_pr_open(repo, url)

    # Salvaguarda: la rama base debe seguir intacta
    remote_sha = git("ls-remote", "origin", f"refs/heads/{base}").split()[0]
    if remote_sha != base_sha:
        sys.exit(f"✗ La rama {base} ha cambiado durante el turno ({base_sha[:8]} → {remote_sha[:8]}). Revísalo.")
    log(f"Rama {base} intacta ({base_sha[:8]}).")


def post_review(repo, url, head_sha, review):
    """Publica los comentarios del Revisor anclados a líneas del diff (revisión tipo COMMENT).

    Si GitHub rechaza alguna línea (fuera del diff), los publica como un comentario general.
    """
    number = url.rstrip("/").rsplit("/", 1)[-1]
    comments = [{"path": c["path"], "line": int(c["line"]), "side": "RIGHT", "body": c["body"]}
                for c in review["comentarios"]]
    payload = {"commit_id": head_sha, "event": "COMMENT", "comments": comments,
               "body": f"🔍 **Revisor (Night Shift)**: {review['informe']}"}
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{number}/reviews", "--input", "-"],
                         input=json.dumps(payload), capture_output=True, text=True)
    if out.returncode == 0:
        return log(f"Revisión publicada con {len(comments)} comentario(s) en línea.")
    log(f"⚠ GitHub rechazó los comentarios en línea ({out.stderr.strip()[:200]}); "
        "se publican como comentario general.")
    notes = "\n".join(f"- `{c['path']}:{c['line']}` — {c['body']}" for c in comments)
    run(["gh", "pr", "comment", url, "-R", repo, "--body",
         f"{payload['body']}\n\n{notes}"], "/")


def check_pr_open(repo, url):
    """Comprueba que la PR sigue abierta y sin auto-merge; lo desactiva si alguien lo activó."""
    info = json.loads(run(["gh", "pr", "view", url, "-R", repo, "--json",
                           "state,autoMergeRequest"], "/"))
    if info["state"] != "OPEN":
        sys.exit(f"✗ La PR {url} está en estado {info['state']}, debería estar abierta.")
    if info["autoMergeRequest"]:
        run(["gh", "pr", "merge", url, "-R", repo, "--disable-auto"], "/")
        log("⚠ Auto-merge estaba activado en la PR; desactivado.")
    log("PR abierta, sin auto-merge, a la espera de revisión.")


def main():
    ap = argparse.ArgumentParser(description="Night Shift: flujo nocturno multiagente sobre issues de GitHub")
    ap.add_argument("repo", help="owner/repo en GitHub")
    ap.add_argument("--keep", action="store_true", help="no borrar el directorio temporal")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="night-shift-", delete=not args.keep) as tmp:
        log(f"Inicio — {args.repo}")
        run_shift(args.repo, f"{tmp}/repo")
        log("Fin.")


if __name__ == "__main__":
    main()
