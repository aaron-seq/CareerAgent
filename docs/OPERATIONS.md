# Operations and recovery

[Overview](../README.md) | [Usage](USAGE.md) | [Dependency locks](../requirements/locks/README.md)

## Backups and exports

The app creates an ignored, mode-0600 `.careeragent_key` on its first encrypted
write unless `CAREERAGENT_ENCRYPTION_KEY` is supplied. Keep this key stable and
back it up with `careeragent.db` and `careeragent_data/`; losing it makes
encrypted data unreadable and changes suppression-list hashes. Deployment
operators can supply a managed key instead. See [`.env.example`](../.env.example) for supported
settings and the [security policy](../SECURITY.md) for remaining risks.

ZIP exports are readable personal data, not a replacement for that backup. They
include local files, saved CVs, jobs, application records with the CV each one
used, and workspace choices. If a stored file is damaged, the export continues
and its `README.txt` names what is missing. Each export also stays in
`careeragent_data/exports/`; remove both copies when no longer needed.

## Upgrading

1. Stop the app and back up `.careeragent_key`, `careeragent.db` and
   `careeragent_data/` together.
2. Get the new version: `git pull`.
3. Run `python3 -m scripts.setup --runtime` again to update dependencies.
4. Start the app. It upgrades a SQLite database by itself and first writes a
   private copy next to it, named `careeragent.backup-<revision>.db`. If the
   upgrade fails, the database keeps its previous content and the app says why.
5. In **Pipeline**, choose **Re-score matches**. Scores saved by an earlier version are
   withheld until you do.

Delete the backup copy once you are satisfied; it holds the same data as the
original. Do not create a new key, and do not open a database with an older
version than the one that last used it.

From Python 3.9 or 3.10, which are no longer supported, install Python 3.11.5 or
newer and create a new `.venv` as in the
[quick start](../README.md#quick-start). Keep the same data and key.

## Local deployment

The container and Compose configuration support local self-hosting. Shared
hosting still needs authentication, user isolation, and the security work
listed in the [security policy](../SECURITY.md).

### Docker

Compose starts the app and its Ollama service on a private network:

```bash
docker compose up -d --build
docker compose exec ollama ollama pull llama3.1:8b
```

The app port is published on the host's loopback interface. The container runs
as UID 1000. A Docker-managed `careeragent-data` volume is initialized with the
correct permissions, including on a fresh clone. SQLite, encrypted artifacts,
and the generated key all live there. Back up the volume together; `docker
compose down` preserves it, while `docker compose down --volumes` deletes it.

If upgrading from the earlier `./careeragent_data` bind mount, keep that directory
and its encryption key. To continue using it, add a `compose.override.yaml` file:

```yaml
services:
  careeragent:
    volumes:
      - ./careeragent_data:/app/careeragent_data
```

That existing host directory must be writable by UID 1000. Do not start with an
empty replacement volume and assume the old records have been migrated.
Compose uses `http://ollama:11434` internally, independently of a host-local
`OLLAMA_BASE_URL` in `.env`. From `.env` it passes on only `OLLAMA_MODEL`,
`GROQ_API_KEY` and `CAREERAGENT_ENCRYPTION_KEY`; add others, such as the Adzuna
keys, in the override file. Gmail credentials are optional and are not mounted
by default; configure private mounts and `GMAIL_CREDENTIALS_PATH` /
`GMAIL_TOKEN_PATH` explicitly when enabling Gmail.

Build the container:

```bash
docker build -t careeragent .
docker run -p 127.0.0.1:8501:8501 careeragent
```

For a build behind a TLS-inspecting proxy, provide its trusted CA bundle as a
BuildKit secret, without disabling TLS verification or copying it into the image:

```bash
docker build --secret id=pip_ca_bundle,src=/path/to/trusted-ca-bundle.pem -t careeragent .
```

## Database and digest commands

`alembic upgrade head` does the same upgrade by hand, but without writing a
backup copy. It uses `DATABASE_URL` from the environment or `.env`.

Postgres needs a driver that the locks do not include
(`pip install "psycopg[binary]"`), and the app never upgrades it. If the app created the tables of an
existing Postgres database, record its version once with
`alembic stamp 3c90c531157f`, then run `alembic upgrade head`. Postgres has no
integration tests yet, so back up the database and try it with a copy first.

```bash
python -m scripts.send_digest --dry-run
```

`--dry-run` prints the digest without sending it. Delivery needs
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, or `DISCORD_WEBHOOK_URL`. Set these
and `DATABASE_URL` in the environment: this command does not read `.env`.
Invalid settings, database failures and rejected deliveries return a failure
status; there are no automatic retries. Match scores refer to the CV used for
the last refresh in the app, and a job that changed since then is listed without
a score.

`python -m scripts.fetch_datasets --uk` refreshes the UK visa sponsor list; see
[enrichment datasets](../core/enrichment/data/README.md) for the US one. A failed
or invalid download leaves the previous file in place.

## Existing local artifacts

Legacy plaintext JSON remains readable. After backing up your data and keeping
the original encryption key available, explicitly encrypt those artifacts:

```bash
python - <<'PY'
from dotenv import load_dotenv
from core.storage import LocalStorage
load_dotenv(".env")
print("Encrypted artifacts:", LocalStorage().encrypt_legacy_artifacts())
PY
```

The migration is atomic per file and repeatable. Readable exports are excluded.
Do not delete an existing key or generate a replacement when a decryption fails.

## Outreach limits

Gmail draft creation rechecks the current content and recipient, includes the
approved sender/opt-out footer, and records successful exports. The local
workflow permits 25 Gmail draft exports per day with a minimum 30-second gap;
previews do not consume that quota. SQLite serializes concurrent export checks.
The Postgres advisory-lock path requires integration validation before deployment.
The app creates drafts for human review and does not send email. It cannot limit
messages sent manually in Gmail. Unknown MX status blocks draft export until
verification can be completed.
