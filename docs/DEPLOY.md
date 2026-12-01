# Deploying InForce for free

InForce deploys as **one container**: the read API (FastAPI) serving the built workbench on the
same origin. It needs a MongoDB database. The free combination this guide uses:

| Piece | Service | Free plan (checked 2026-11-26) |
|---|---|---|
| App container | [Render](https://render.com) web service | 512 MB RAM, a fraction of a CPU, sleeps after 15 minutes without traffic (the next request waits about a minute), 750 instance hours per workspace per month |
| Database | [MongoDB Atlas](https://www.mongodb.com/atlas) M0 cluster | 512 MB storage, a real replica set, paused after 30 days with no connections |

InForce uses about 40 MB of the database (35 MB of data, 18 MB of indexes before compression) and
about 60 MB of the container's memory. Free plans change: check both pricing pages before you rely
on them. Render's own docs say free instances are for trying things out, not for production.

Everything the deployment needs is in the repository: `Dockerfile`, `.dockerignore`,
`render.yaml` (a Render Blueprint). CI builds the image on every run, starts it the way Render does
(`PORT=10000`, 512 MB), and runs a browser smoke test against it.

## 1. The database (MongoDB Atlas)

1. Create a free Atlas account and a **Free (M0)** cluster. Choose the cloud region nearest the
   Render region you will use: `render.yaml` says `oregon`, which pairs with AWS `us-west-2`
   (Frankfurt pairs with `eu-central-1`, and so on).
2. **Database users.** Create two, each with a long random password:
   * `inforce-loader`, with read and write access to the `inforce` database. You use it only from
     your own machine, to load the data.
   * `inforce-reader`, with **read-only** access to the `inforce` database. The deployed app uses
     this one, so even a leaked app credential cannot change the data.
3. **Network access.** Add your own IP address (for loading). For Render, allow `0.0.0.0/0`:
   Render's free services have no fixed outbound IP addresses, so Atlas cannot list them. That is
   why the app's user can only read, the password is long and random, and Atlas requires TLS.
4. **Connection string.** Atlas shows one under *Connect → Drivers*:
   `mongodb+srv://<user>:<password>@<cluster-host>/?retryWrites=true&w=majority`.
   Put the database name before the `?`: `...mongodb.net/inforce?retryWrites=true&w=majority`.
   Percent-encode special characters in the password (`@` as `%40`, `:` as `%3A`, `/` as `%2F`).

## 2. The data (from your machine, once)

The corpus is fetched from the official APIs and parsed locally, then loaded into Atlas:

```bash
make setup                 # backend toolchain
make ingest                # fetch the corpus into ./data (about 15 minutes the first time)
MONGODB_URI='mongodb+srv://inforce-loader:<password>@<cluster-host>/inforce?retryWrites=true&w=majority' make load
MONGODB_URI='mongodb+srv://inforce-loader:<password>@<cluster-host>/inforce?retryWrites=true&w=majority' make graph-load
MONGODB_URI='mongodb+srv://inforce-loader:<password>@<cluster-host>/inforce?retryWrites=true&w=majority' make embed
```

`graph-load` derives which text was in force when (DESIGN §8.5) and writes the edges and derived
versions (about 4 MB). `embed` computes the search vectors on your machine (about four minutes,
7 MB in the database); the server only loads them and its small query encoder, which is part of
the image. Restart the service after either, so it loads the new rows. `load` is idempotent: run it again and it reports `changed rows: 0`; so is
`graph-load` (its second run inserts and updates nothing). Error messages never print the
password (the URI is redacted). The free cluster queues writes above its operation limit, so the
first load can take a few minutes.

## 3. The app (Render)

1. Sign in to Render with GitHub and give it access to this repository (private repositories
   work).
2. **New → Blueprint**, pick the repository. Render reads `render.yaml` and proposes one free web
   service, `inforce`, built from the `Dockerfile`.
3. It asks for `MONGODB_URI`: enter the **reader** connection string
   (`mongodb+srv://inforce-reader:<password>@<cluster-host>/inforce?retryWrites=true&w=majority`).
   It is stored in Render, never in the repository.
4. Apply. The first build takes several minutes. Render checks `/api/health` before it sends
   traffic to a new deploy, so a deploy that cannot reach the database never goes live.

The app is then at `https://<service-name>.onrender.com`. Every push to `main` redeploys it
(`autoDeployTrigger: commit`).

## 4. Check it

```bash
curl https://<service-name>.onrender.com/api/health
# {"status":"ok","documents":507,"clauses":46053}

cd web && npm ci && npx playwright install chromium
E2E_BASE_URL=https://<service-name>.onrender.com npx playwright test --project=deployed
```

The smoke test opens the site, searches, opens a document and checks its clause tree renders. Any
console error fails it, including a content-security-policy violation. If the service was asleep,
the first request takes about a minute.

## Run the same container locally

```bash
make mongo-up && make load          # local database with the corpus
make image                          # docker build -t inforce .
make image-run                      # http://localhost:8080 against the local database (Ctrl-C stops it)
```

## What the container does

* Runs as a non-root user, with locked dependencies and no development tools.
* Listens on `$PORT` (Render sets it; 8000 otherwise) on all interfaces, and trusts the host
  proxy's `X-Forwarded-*` headers (nothing in the app makes security decisions from them).
* Serves the workbench: `/assets/*` cached for a year (file names change with content),
  `index.html` never cached, client-side routes answered with `index.html`, unknown `/api` paths
  with a JSON 404. Only files inside the build are served. Source maps are not shipped.
* Sends `Content-Security-Policy` (scripts, styles, data and fonts from its own origin only),
  `X-Content-Type-Options`, `X-Frame-Options` and `Referrer-Policy`, and compresses responses.

## Limits to know

* **Read-only.** The deployed API only reads public-domain regulatory text, so it has no login.
  The review and approval features (Shifts 12–13) write data and must not be deployed before
  authentication exists (ADR-010).
* **Cold starts.** After 15 idle minutes the next visitor waits about a minute.
* **Atlas pauses** a free cluster after 30 days with no connections; resume it in the Atlas UI.
* **No agent features yet.** From Shift 09 the agent runs in one of three modes (ADR-016): a
  free-tier provider (an API key from, for example, Groq or Google AI Studio), the paid Anthropic
  API with a monthly spending limit, or recorded runs only (no key, $0). The key will be a
  `sync: false` secret in `render.yaml`, like `MONGODB_URI`.
