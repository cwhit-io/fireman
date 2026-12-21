# Django Template

A batteries-included Django project template — production-ready from day one.

**Stack:**

| Layer | Technology |
|---|---|
| Web framework | Django 6 |
| ASGI server | Daphne |
| WebSockets | Django Channels |
| Background tasks | Celery + Redis |
| REST API | Django Ninja (OpenAPI / pydantic v2) |
| CSS | Tailwind CSS v4 |
| Hypermedia | htmx |
| Reactivity | Alpine.js |
| Static files | WhiteNoise |
| Auth | Custom `User(AbstractUser)` |
| Dev reloading | django-browser-reload |

---

## Requirements

- Python 3.11+
- Node.js 18+
- Redis (Celery broker; also used for production channel layer)

---

## Quick start

**With Docker (recommended):**

```bash
git clone <repo-url> my-project
cd my-project
cp .env.example .env   # set SECRET_KEY at minimum
make docker-build && make docker-up
```

**Without Docker (local `.venv`):**

```bash
git clone <repo-url> my-project
cd my-project
make setup       # creates .venv, installs deps, generates .env with SECRET_KEY, runs migrations, collects static
make run         # starts Daphne + Celery worker + Tailwind in parallel
```

Daphne binds to `0.0.0.0:8085` by default. Override with:

```bash
make dev HOST=127.0.0.1 PORT=8000
```

Run tests:

```bash
make test
```

See all available commands:

```bash
make help
```

---

## Makefile reference

| Command | Description |
|---|---|
| `make setup` | Full bootstrap: create `.venv`, install deps, generate `.env`, migrate, collectstatic |
| `make run` | Start Daphne + Celery worker + Tailwind in parallel |
| `make dev` | Start Daphne ASGI server only |
| `make worker` | Start Celery worker only |
| `make tailwind` | Watch and rebuild Tailwind CSS only |
| `make install` | Install Python + Node dependencies |
| `make env` | Create `.env` from `.env.example` with a generated `SECRET_KEY` (skips if `.env` exists) |
| `make migrate` | Apply database migrations |
| `make makemigrations` | Create new migrations |
| `make collectstatic` | Collect static files |
| `make check` | Run Django deployment checks (`manage.py check --deploy`) |
| `make startapp name=myapp` | Scaffold a new app in `apps/myapp/` with correct `AppConfig` naming |
| `make superuser` | Create a Django superuser |
| `make shell` | Open Django shell |
| `make test` | Run pytest with coverage report |
| `make docker-build` | Build Docker images |
| `make docker-up` | Start all services in the background |
| `make docker-up-dev` | Start all services + Tailwind watch (dev) |
| `make docker-down` | Stop and remove containers |
| `make docker-logs` | Tail logs for all services |
| `make docker-shell` | Open a shell in the web container |
| `make docker-manage cmd="..."` | Run a `manage.py` command inside the web container |
| `make lint` | Lint code with ruff |
| `make format` | Auto-format code with ruff |
| `make clean` | Remove `__pycache__`, `.pyc` files, and `db.sqlite3` |
| `make reset` | Full teardown and rebuild (`clean` + `setup`) |

---

## Manual setup

### 1. Clone the repository

```bash
git clone <repo-url> my-project
cd my-project
```

### 2. Python virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

### 3. Python dependencies

```bash
pip install -r requirements.txt
```

### 4. Environment variables

```bash
cp .env.example .env
# Edit .env — at minimum set a unique SECRET_KEY:
#   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Key variables in `.env`:

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.dev` | Active settings module |
| `SECRET_KEY` | *(required)* | Django secret key |
| `DEBUG` | `True` | Debug mode |
| `DATABASE_URL` | `sqlite:///db.sqlite3` | Database connection |
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker + prod channels |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Allowed hostnames |

### 5. Node dependencies

Copies Alpine.js and htmx to `static/js/` and builds Tailwind CSS automatically via `postinstall`.

```bash
npm install
```

### 6. Database migrations

```bash
python manage.py migrate
```

### 7. Superuser (optional)

```bash
python manage.py createsuperuser
```

---

## Docker

Requires [Docker Desktop](https://www.docker.com/products/docker-desktop/) or Docker Engine + Compose plugin.

The compose stack includes:

| Service | Image | Purpose |
|---|---|---|
| `web` | local build | Daphne ASGI server (runs migrate + collectstatic on start) |
| `worker` | local build | Celery worker |
| `redis` | `redis:7-alpine` | Celery broker + channel layer |
| `db` | `postgres:16-alpine` | PostgreSQL database |

Tailwind CSS is built into the image at build time (`npm install` → `postinstall`). For active CSS development, a `docker-compose.dev.yml` overlay adds a Tailwind watch container:

```bash
# First time
cp .env.example .env   # edit SECRET_KEY at minimum
make docker-build
make docker-up          # or: make docker-up-dev (includes Tailwind watch)

# Subsequent starts
make docker-up

# Start with Tailwind watch for active CSS dev
make docker-up-dev

# Tail logs
make docker-logs

# Run management commands
make docker-manage cmd="createsuperuser"
make docker-manage cmd="makemigrations"

# Open a shell
make docker-shell

# Stop everything
make docker-down
```

> The `web` container runs `migrate` and `collectstatic` automatically on startup.
> `DATABASE_URL` and `REDIS_URL` in `docker-compose.yml` override the values in your `.env` to point at the containerised services.

---

## Running the project (local, no Docker)

### Development server

```bash
make dev         # Daphne on 0.0.0.0:8085
make run         # Daphne + Celery + Tailwind in parallel
```

Visit [http://localhost:8085](http://localhost:8085).

### Celery worker

```bash
make worker
```

> Requires Redis on `localhost:6379`. Install: `brew install redis` / `sudo apt install redis-server`.

### Tailwind CSS (watch mode)

```bash
make tailwind
```

---

## Project structure

```
├── apps/                    # Project-specific Django apps (add yours here)
├── config/
│   ├── settings/
│   │   ├── base.py          # Shared settings (environ, WhiteNoise, Channels, Celery)
│   │   ├── dev.py           # Dev overrides (browser-reload, plain static storage)
│   │   └── prod.py          # Prod overrides (Redis channels, security headers, SMTP)
│   ├── api.py               # Django Ninja API instance + endpoints
│   ├── asgi.py              # Channels ASGI router
│   ├── celery.py            # Celery app
│   ├── urls.py              # Root URL config
│   └── wsgi.py
├── core/                    # Main application
│   ├── migrations/
│   ├── templates/core/
│   │   └── index.html       # htmx + Alpine.js demo page
│   ├── admin.py             # UserAdmin
│   ├── consumers.py         # WebSocket consumer (Channels)
│   ├── models.py            # Custom User model
│   ├── routing.py           # WebSocket URL routes
│   ├── tasks.py             # Celery tasks
│   ├── tests.py             # pytest tests
│   ├── urls.py
│   └── views.py
├── templates/
│   └── base.html            # Base template (Tailwind, htmx, Alpine)
├── static/
│   ├── css/
│   │   ├── input.css        # Tailwind CSS entry point
│   │   └── output.css       # Built CSS (generated, gitignored)
│   └── js/
│       ├── alpine.min.js    # Copied from node_modules (gitignored)
│       └── htmx.min.js      # Copied from node_modules (gitignored)
├── .env                     # Local env vars (gitignored)
├── .env.example             # Env template (committed)
├── conftest.py              # pytest fixtures
├── Makefile                 # Common dev commands
├── package.json
├── pytest.ini
├── requirements.txt
└── tailwind.config.js
```

---

## Settings

Settings are split into three modules under `config/settings/`:

- **`base.py`** — shared across all environments
- **`dev.py`** — development only (browser-reload, plain static storage)
- **`prod.py`** — production (Redis channel layer, all security headers)

The active module is controlled by `DJANGO_SETTINGS_MODULE` in `.env`. Defaults to `config.settings.dev`.

To run in production mode locally:

```bash
DJANGO_SETTINGS_MODULE=config.settings.prod python manage.py check --deploy
```

---

## API

Django Ninja exposes a REST API at `/api/`. Add endpoints in [config/api.py](config/api.py).

All Ninja routes under `/api/` (including `GET /api/hello` and `/api/docs`) require:

```
Authorization: Bearer <PRINTOPS_API_TOKEN>
```

Set `PRINTOPS_API_TOKEN` (or alias `FIREMAN_API_TOKEN`) in `.env`. Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. Do not commit the real token. The Django session-authenticated web UI is unchanged; this gate applies only to the Ninja API.

- **Swagger UI:** [http://127.0.0.1:8085/api/docs](http://127.0.0.1:8085/api/docs) (also requires the bearer token)
- **Example:** `GET /api/hello` with a valid bearer token → `{"message": "Hello from Django Ninja!"}`
- **Upload / send:** `POST /api/jobs/upload` and `POST /api/routing/{job_id}/send` accept optional query param `routing_preset_id` so `send_job_task` can reach Fiery.

The MCP server (source in [`mcp/`](mcp/README.md), package `fireman_mcp`; it runs as its own process) binds `127.0.0.1:8766` only and is never exposed directly. Ember publishes it at `https://ember.bhm.li/mcp`: `core/mcp_proxy.py` wraps the ASGI application and forwards the MCP paths (`/mcp`, `/login`, `/authorize`, `/token`, `/register`, `/revoke`, `/.well-known/oauth-*`) to that loopback port; every other path goes to Django untouched. Set `MCP_PROXY_ENABLED=False` in `.env` to turn the proxy off, or `MCP_UPSTREAM_URL` to point it elsewhere. Do not bind the MCP server to `0.0.0.0`.

The proxy is enabled by default, which suits a host running the MCP server. Turn it off where the MCP server is unreachable, or `/mcp` returns 502 instead of Django's 404.

In Docker Compose the MCP server is the optional `mcp` service, under `profiles: [mcp]`. It is off by default; set `COMPOSE_PROFILES=mcp` in `.env` to run it. It shares the `web` container's network namespace, so it stays on `127.0.0.1:8766` and calls the backend at `http://127.0.0.1:8085`. Compose builds it from `./mcp`; CI publishes it as `ghcr.io/cwhit-io/fireman-mcp` (override with `MCP_IMAGE`). Without the profile, set `MCP_PROXY_ENABLED=False`.

---

## WebSockets

A sample chat consumer is wired up at `ws/chat/<room_name>/`.

```javascript
const ws = new WebSocket("ws://127.0.0.1:8000/ws/chat/myroom/");
ws.onmessage = (e) => console.log(e.data);
ws.send(JSON.stringify({ message: "Hello!" }));
```

Add consumers in `core/consumers.py`, register routes in `core/routing.py`.

---

## Celery tasks

```python
# core/tasks.py
from celery import shared_task

@shared_task
def my_task(name):
    return f"Hello, {name}!"
```

```python
# from a view
from core.tasks import my_task
my_task.delay("World")
```

---

## Custom User model

`core.User` extends `AbstractUser`. Always use `AUTH_USER_MODEL` / `get_user_model()` for references:

```python
from django.contrib.auth import get_user_model
User = get_user_model()
```

---

## Static files

In development, Django serves static files directly. In production, WhiteNoise serves them via `CompressedManifestStaticFilesStorage`. Run `collectstatic` before deploying:

```bash
make collectstatic
# or
python manage.py collectstatic --no-input
```

---

## Testing

```bash
make test
```

Tests live in `core/tests.py`. Fixtures are in `conftest.py`. Settings default to `config.settings.dev` (see `pytest.ini`).

## Printing / CUPS troubleshooting

When CUPS is used as the print delivery path, these commands help inspect the queue and recover a stuck or disabled printer.

```bash
# Show all current CUPS jobs
lpstat -o

# Show detailed state for the Fiery printer
lpstat -p fiery_hold -l

# Show all jobs that are not completed
lpstat -W not-completed -o

# Cancel all queued jobs for the printer
sudo cancel -a fiery_hold

# Re-enable a printer disabled by CUPS
sudo cupsenable fiery_hold

# Optionally disable and re-enable if the printer needs a reset
sudo cupsdisable fiery_hold
sudo cupsenable fiery_hold
```

If CUPS disabled the printer after a backend or filter failure, `sudo cupsenable fiery_hold` is the normal recovery step. Clearing stuck jobs with `sudo cancel -a fiery_hold` is useful when old or stalled jobs are blocking new submissions.

## Linting & formatting

```bash
make lint     # ruff check
make format   # ruff format
```

---

## Ask Ember browser chat

Set `ASK_EMBER_ORCA_BOT_ID`, `ASK_EMBER_ORCA_CLI`, and
`ASK_EMBER_ORCA_MAILBOX` in the Fireman web service environment. Apply the
Django migrations before enabling the feature. Use a dedicated Orca terminal
mailbox that stays open and is reachable by the web service account.

Orca runs these CLI questions with the bot owner's access. Configure a bot
with print-help-only access, without private integrations or privileged tools,
before enabling the feature for staff. Fireman links a separate Orca chat
to each signed-in account and stores its latest 30 messages. Orca retains
its own chat history.

## Production checklist

- [ ] Set a strong `SECRET_KEY` in `.env`
- [ ] Set `DEBUG=False`
- [ ] Set `DJANGO_SETTINGS_MODULE=config.settings.prod`
- [ ] Set `DATABASE_URL` to a production database
- [ ] Set `REDIS_URL` to your Redis instance
- [ ] Set `ALLOWED_HOSTS` to your domain(s)
- [ ] Set `EMAIL_*` variables for transactional email
- [ ] Run `python manage.py collectstatic`
- [ ] Run `python manage.py check --deploy`

Changes to this repo go through pull requests reviewed by Foreman; see the Ben PR process.
