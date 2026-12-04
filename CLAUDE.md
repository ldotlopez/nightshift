# Night Shift

Prueba de concepto de un turno nocturno multiagente con Claude Code sobre las issues de un repo de GitHub.

## Estructura

- `night_shift.py` — orquestador. Un subproceso `claude -p` por agente (Lector, Coordinador, Arquitecto, Implementador, Revisor). Solo stdlib.
- `entrypoint.sh` — arranque del contenedor: rechaza root, crea un HOME escribible si el UID no existe, configura `gh` como credential helper de git.
- `Dockerfile`, `compose.yaml`, `.env.example` — ejecución en contenedor efímero (`docker compose run --rm`).

## Decisiones

- Enfoque deliberadamente simple: un único proyecto por ejecución, sin archivo de configuración; el repo es el único argumento.
- Máximo 2 rondas de corrección Revisor ↔ Implementador. Si no se aprueba, la PR se abre como borrador.
- El Revisor devuelve `comentarios` anclados a líneas del diff; los del último turno se publican como revisión COMMENT (fallback: comentario general si la API da 422). También se pasan al Implementador en cada corrección.
- El Implementador y el Coordinador conservan sesión con `--resume`; el Revisor siempre empieza de cero.
- Las PRs nunca se fusionan: reglas comunes (`RULES`) por `--append-system-prompt`, la PR la crea el script, y se verifica al final que sigue abierta sin auto-merge y que la rama base no cambió.
- Nunca corre como root (Claude Code rechaza `--dangerously-skip-permissions` como root).
- Python ≥ 3.12 (`TemporaryDirectory(delete=...)`).

## Comprobaciones

No hay tests. Lo mismo que ejecuta CI:

```bash
python3 -m py_compile night_shift.py
sh -n entrypoint.sh
cp .env.example .env && docker compose config --quiet
docker build -t night-shift:dev .
```

## Releases

Empujar un tag `v*` publica la imagen en `ghcr.io/ldotlopez/night-shift` (versión y `latest`) y crea la release de GitHub.
