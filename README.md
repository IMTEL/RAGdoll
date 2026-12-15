# RAGdoll

FastAPI backend for a VR chatbot with Retrieval-Augmented Generation (RAG). Hosted instance: https://iplvr.it.ntnu.no

## Prerequisites
- [Git](https://git-scm.com/downloads)
- [uv](https://docs.astral.sh/uv/) (Python 3.12)
- [Docker](https://www.docker.com/products/docker-desktop)
- [iplvr-infra](https://github.com/IMTEL/iplvr-infra) running locally: it provides MongoDB, Keycloak and Mailpit

## Setup
```sh
git clone https://github.com/IMTEL/RAGdoll.git
cd RAGdoll
uv sync --dev
cp .env.example .env   # then edit the values
```

`.env.example` is the source of truth for configuration. Notable settings:

| Variable | Purpose |
|---|---|
| `FERNET_KEY` | Encrypts stored provider API keys. Accepts a comma-separated list: the first key encrypts, all keys decrypt (rotation). |
| `KEYCLOAK_*` | Keycloak realm, client and issuer/JWKS settings for login. Keycloak itself runs in iplvr-infra. |
| `AUTH_BOOTSTRAP_ENABLED` | Debug bootstrap of auth data (needs a logged-in user). Keep `false` in production. |
| `PUBLIC_SPEECH_ENDPOINTS` | Default `false`: STT, TTS and translate need `Authorization: Bearer <user JWT or access key>`; with an access key also send `X-Agent-Id` (not needed with a user JWT). |
| `LOG_LEVEL`, `LOG_FILE` | Log level (default `INFO`) and optional rotating log file. |
| `LOG_CONVERSATIONS` | Default `false`. When `true`, user messages and agent responses are logged. |
| `LLM_TIMEOUT_SECONDS` | Timeout for LLM and embedding requests. |
| `STT_MAX_CONCURRENCY`, `TTS_MAX_CONCURRENCY` | Concurrent Whisper / Piper jobs. |
| `MAX_UPLOAD_MB` | Maximum document upload size (default 50). |
| `PROGRESS_TTL_HOURS` | Lifetime of upload progress records (default 24). |
| `MONGODB_PROGRESS_COLLECTION`, `MONGODB_UPLOAD_TASKS_COLLECTION` | Collections for progress and upload tasks. |

## Running locally

Start iplvr-infra first (see "Local development" in its README). It runs MongoDB, Keycloak and
Mailpit for every app:
- Keycloak: http://localhost:8080
- Mailpit inbox (password reset emails): http://localhost:8025

### With Docker Compose (backend, LibreTranslate)
```sh
docker compose -f docker-compose.local.yml up --build
```
- API: http://localhost:8000 (docs at `/docs`)

### Backend only
With iplvr-infra running:
```sh
uv run uvicorn src.main:app --reload
curl http://127.0.0.1:8000/ping    # {"status":"I AM ALIVE!"}
```

## Tests
```sh
uv run pytest
```
`pytest-env` sets `RUNNING_TESTS=true`, which makes the app use test-safe configuration. No MongoDB is needed: `tests/conftest.py` replaces pymongo with mongomock (this is also what CI runs).

To run against a real MongoDB instead, set `USE_MONGOMOCK=false` (environment or `.env`; default `true`). The tests then use `MOCK_MONGODB_URI` and `MOCK_MONGODB_DATABASE`, which is how to check behaviour mongomock does not model, such as TTL indexes. Every collection in that database is emptied before each test, so the database name must contain `test` (the default is `test_database`); use a throwaway server:
```sh
docker run -d --name ragdoll-test-mongo -p 127.0.0.1:27019:27017 mongo:7
USE_MONGOMOCK=false MOCK_MONGODB_URI=mongodb://localhost:27019 uv run pytest
```

`tests/integration/test_keycloak_live.py` runs RAGdoll's token check and Keycloak admin client against a real Keycloak, in a throwaway realm it creates and deletes. It is skipped unless `KEYCLOAK_TEST_URL` is set:
```sh
docker run -d --name ragdoll-test-keycloak -p 127.0.0.1:8081:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \
  quay.io/keycloak/keycloak:26.0 start-dev
KEYCLOAK_TEST_URL=http://localhost:8081 uv run pytest tests/integration
```

CI runs the suite both ways: with mongomock (job "Tests"), and against a real MongoDB and Keycloak started inside the job (job "Integration"). Neither needs any GitHub secrets; only pushing the Docker image to the registry does, and that step is skipped when `HARBOR_USER` / `HARBOR_TOKEN` are not set.

Lint and format checks:
```sh
uv run ruff check --no-fix src tests
uv run ruff format --check src tests
```

## Upgrading / deploy notes
- Run `uv run python scripts/migrate_hash_access_keys.py` (options: `--dry-run`, `--drop-plaintext`) to convert stored access keys to hashes. Access keys now use the `rgd_` format and are shown only once, when created.
- Run `uv run python scripts/rebuild_faiss_index.py --all` once after deploying (or `--agent-id <id>` for one agent). It drops stale vectors from replaced documents and is safe while the backend runs. Older indexes are converted on first update or removal (or by `rebuild_faiss_index.py`).
- Provider API keys are never returned by the API.

## Further reading
- [Deploy on a server](docs/manuals/deploy_on_server.md)
- [Async document upload](docs/manuals/async_document_upload.md)
- [Local translation setup](docs/manuals/local_translation_setup.md)
- [Piper TTS voices](docs/manuals/tts_piper_voice_setup.md)
- [Architecture](docs/architecture/architectural_design.md)

## Contributors

<table align="center">
  <tr>
    <td align="center">
      <a href="https://github.com/tobiasfremming">
          <img src="https://github.com/tobiasfremming.png?size=100" width="100px;"/><br />
          <sub><b>Tobias Fremming</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/haluboi">
          <img src="https://github.com/haluboi.png?size=100" width="100px;"/><br />
          <sub><b>Halvor Heien Førde</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/peter-olai">
          <img src="https://github.com/peter-olai.png?size=100" width="100px;"/><br />
          <sub><b>Peter Olai Johnsen</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/hallvardvo">
          <img src="https://github.com/hallvardvo.png?size=100" width="100px;"/><br />
          <sub><b>Hallvard Vatnar Olsen</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/erikleblanc">
          <img src="https://github.com/erikleblanc.png?size=100" width="100px;"/><br />
          <sub><b>Erik Le Blanc Pleym</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/selinyo">
          <img src="https://github.com/selinyo.png?size=100" width="100px;"/><br />
          <sub><b>Selin Yuki Øzkan</b></sub>
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/snobohle">
          <img src="https://github.com/snobohle.png?size=100" width="100px;"/><br />
          <sub><b>Erik Olsen Bøhle</b></sub>
      </a>
    </td>
  </tr>
</table>
