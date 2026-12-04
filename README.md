# Night Shift

[![CI](https://github.com/ldotlopez/night-shift/actions/workflows/ci.yml/badge.svg)](https://github.com/ldotlopez/night-shift/actions/workflows/ci.yml)
[![Release](https://github.com/ldotlopez/night-shift/actions/workflows/release.yml/badge.svg)](https://github.com/ldotlopez/night-shift/actions/workflows/release.yml)

Turno de noche multiagente con Claude Code: cada noche toma una issue abierta de un repo de GitHub, la implementa, la revisa y abre una PR.

Prueba de concepto: un solo script en Python, sin configuración más allá del repo y los tokens.

## Flujo

| Paso | Agente | Modelo | Qué hace |
|---|---|---|---|
| 1 | Lector | Haiku | Lista las issues abiertas en JSON Lines compacto |
| 2 | Coordinador | Opus | Elige la tarea (agrupa issues dependientes) |
| 3 | Arquitecto | Opus | Escribe un plan de implementación concreto |
| 4 | Implementador | Sonnet | Implementa y hace commit; conserva la sesión (`--resume`) |
| 5 | Revisor | Opus | Revisa desde cero; hasta 2 rondas de corrección con el Implementador |
| 6 | Coordinador | Opus | Redacta la PR y el script la abre (`Closes #n`). Si no se aprobó, como **borrador** |

### Qué encontrarás en la PR por la mañana

- Descripción del Coordinador: qué cambia y por qué, decisiones, riesgos y qué revisar o probar a mano.
- Historial plegable de todas las rondas del Revisor y el plan del Arquitecto.
- Los comentarios del último Revisor anclados a las líneas de código (revisión de tipo *comment*). Si GitHub rechaza alguna línea, van como comentario general.
- Coste por agente.
- Si el Revisor no aprobó tras 2 rondas, la PR se abre como **borrador** con un aviso arriba.

**Las PRs nunca se fusionan solas**: la revisión final y el merge son tuyos. Para garantizarlo:

- Todos los agentes reciben por `--append-system-prompt` la prohibición de fusionar, activar auto-merge, aprobar PRs o empujar a la rama base.
- La PR la crea el script con `gh pr create`, no un agente.
- Al final el script comprueba que la PR sigue abierta y sin auto-merge (si lo encuentra activado, lo desactiva), y que la rama base no ha cambiado durante el turno. Si algo falla, termina con error.

Para un bloqueo duro, añade en el repo objetivo un ruleset en la rama base que exija una revisión aprobada: el token no puede aprobar sus propias PRs.

Cada agente es un subproceso `claude -p`. Todo ocurre en un clon nuevo dentro de un directorio temporal que se borra al terminar.

## Uso con Docker (recomendado)

```bash
mkdir -p /opt/stacks/night-shift && cd /opt/stacks/night-shift
# copiar compose.yaml y .env.example
cp .env.example .env && chmod 600 .env   # rellenar tokens y PUID/PGID
docker compose pull                      # o: docker compose build
docker compose run --rm night-shift owner/repo
```

Cron en el host:

```cron
0 2 * * * cd /opt/stacks/night-shift && docker compose run --rm night-shift owner/repo >> /var/log/night-shift.log 2>&1
```

El contenedor no monta nada del host, corre sin root (`user:` configurable con `PUID`/`PGID`), sin capacidades y con límites de memoria, CPU y procesos.

### Variables (`.env`)

| Variable | Descripción |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | Token de `claude setup-token` (o `ANTHROPIC_API_KEY`) |
| `GH_TOKEN` | Fine-grained token limitado al repo: Contents, Issues y Pull requests (read/write) |
| `PUID` / `PGID` | UID/GID con el que corre el contenedor (nunca 0). Por defecto `1000` |

## Uso sin Docker

Requiere Python ≥ 3.12, `claude`, `gh` (autenticado) y `git`. **Solo con un usuario aislado**: los agentes corren con `--dangerously-skip-permissions`.

```bash
python3 night_shift.py owner/repo          # --keep conserva el directorio temporal
```

## Publicación

- `ci.yml`: en cada PR y push a `main` comprueba sintaxis, valida el compose, construye la imagen y hace un smoke test.
- `release.yml`: al empujar un tag `v*` publica `ghcr.io/ldotlopez/night-shift:<versión>` y `:latest`, y crea la release.

```bash
git tag v0.1.0 && git push origin v0.1.0
```
