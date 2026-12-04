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
    log(f"← {agent}: {data.get('total_cost_usd', 0):.2f} USD")
    return data["result"], data["session_id"]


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
    for rnd in range(MAX_ROUNDS + 1):
        text, _ = claude(work, "revisor", f"""Eres el Revisor. Evalúa de forma independiente los \
cambios de `git diff {base}...HEAD` frente al objetivo:
{task_json}
Ejecuta los tests si existen. Responde con JSON: {{"aprobado":true|false,"informe":"..."}}""")
        review = extract_json(text)
        log(f"Revisión {rnd}: {'APROBADO' if review['aprobado'] else 'RECHAZADO'}")
        if review["aprobado"] or rnd == MAX_ROUNDS:
            break
        _, impl_sid = claude(work, "implementador", f"""El Revisor ha encontrado problemas. \
Corrígelos y haz commit:
{review['informe']}""", resume=impl_sid)

    # 6. Coordinador: redacta la PR (la crea el script, nunca se fusiona) o comenta el rechazo
    if review["aprobado"]:
        text, _ = claude(work, "coordinador", f"""La implementación está aprobada en la rama \
{branch}. Redacta la PR (no la crees tú). Responde con JSON: {{"titulo":"...","cuerpo":"..."}} \
con un resumen de los cambios y el informe del Revisor en el cuerpo.
Informe: {review['informe']}""", resume=coord_sid)
        pr = extract_json(text)
        closes = "\n".join(f"Closes #{n}" for n in task["issues"])
        body = f"{pr['cuerpo']}\n\n{closes}\n\n---\n🌙 Night Shift — pendiente de revisión humana, no fusionar automáticamente."
        git("push", "-u", "origin", branch)
        url = run(["gh", "pr", "create", "-R", repo, "--base", base, "--head", branch,
                   "--title", pr["titulo"], "--body", body], work).strip()
        log(f"PR creada: {url}")
        check_pr_open(repo, url)
    else:
        claude(work, "coordinador", f"""La implementación fue rechazada tras {MAX_ROUNDS} rondas. \
Comenta en las issues {task['issues']} con `gh issue comment -R {repo}` el informe del Revisor:
{review['informe']}""", resume=coord_sid)

    # Salvaguarda: la rama base debe seguir intacta
    remote_sha = git("ls-remote", "origin", f"refs/heads/{base}").split()[0]
    if remote_sha != base_sha:
        sys.exit(f"✗ La rama {base} ha cambiado durante el turno ({base_sha[:8]} → {remote_sha[:8]}). Revísalo.")
    log(f"Rama {base} intacta ({base_sha[:8]}).")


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
