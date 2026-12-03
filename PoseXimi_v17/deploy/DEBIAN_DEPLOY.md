# PoseXimi v16 — Debian / npm deployment

This release uses a single Node.js gateway for the browser frontend, PostgreSQL authentication, email OTP and the optional Python AI proxy. **Opening `index.html` with Live Server or deploying this project as static GitHub Pages will NOT provide authentication**. The AI pipeline is an *additional* FastAPI service; npm cannot create the model/router dependencies.

## 0. Requirements

- Debian 12 or newer (recommended), user with sudo
- Node.js **22.12+** (use a maintained Node 22+ LTS; the app calls `process.loadEnvFile`)
- npm matching Node, PostgreSQL 14+, Nginx, DNS hostname and HTTPS certificates
- SMTP account that supports authenticated mail; do not store secrets in Git
- Optional AI: Python 3.11+, the `backend/ai/requirements.txt` stack, pgvector/pose database, external/local model router and available models

## 1. Install platform and copy release

Install PostgreSQL, Nginx and curl from Debian apt. Install Node.js 22+ through a trusted, maintained distribution/repository (Debian's default `nodejs` package may be too old). Confirm:

```bash
node --version
npm --version
sudo apt update
sudo apt install -y postgresql nginx curl certbot python3-certbot-nginx
sudo useradd --system --home /opt/poseximi --shell /usr/sbin/nologin poseximi
sudo mkdir -p /opt/poseximi /etc/poseximi
# Copy the extracted release contents (package.json and server.mjs must sit directly in /opt/poseximi)
sudo cp -a /path/to/PoseXimi_v16/. /opt/poseximi/
sudo chown -R poseximi:poseximi /opt/poseximi
cd /opt/poseximi
sudo -u poseximi npm ci --omit=dev
```

`npm ci` needs an **existing package-lock.json** (included), an internet connection or a warm npm cache. Do not use `npm install` to silently change dependency resolution in production.

## 2. PostgreSQL

Example only. Choose a strong, distinct password and URL-encode reserved characters inside `DATABASE_URL`:

```bash
sudo -u postgres psql -c "CREATE ROLE poseximi_app LOGIN PASSWORD 'REPLACE_ME_STRONG_PASSWORD';"
sudo -u postgres createdb -O poseximi_app poseximi
```

The app's SQL migrations use `gen_random_uuid()` (available in modern PostgreSQL). No AI pose/embedding tables are included in these authentication migrations.

## 3. Secrets (NOT in /opt/poseximi, NOT in Git)

Create `/etc/poseximi/poseximi.env` owned by `root:poseximi` with mode `0640`. Example:

```dotenv
NODE_ENV=production
HOST=127.0.0.1
PORT=5500
APP_ORIGIN=https://poseximi.example.org
TRUST_HTTPS=1
DATABASE_URL=postgresql://poseximi_app:REPLACE_ME@127.0.0.1:5432/poseximi
PGSSLMODE=disable
OTP_SECRET=REPLACE_WITH_64_RANDOM_HEX_CHARACTERS
SMTP_HOST=smtp.gmail.com
SMTP_PORT=465
SMTP_SECURE=true
SMTP_USER=your-verified-mailbox@gmail.com
SMTP_PASS=REPLACE_WITH_GOOGLE_APP_PASSWORD
MAIL_FROM="PoseXimi <your-verified-mailbox@gmail.com>"
AI_BACKEND_URL=http://127.0.0.1:8001
AI_REQUIRE_AUTH=1
AI_MAX_CONCURRENT=34
# Optional: use the same secret configured by the router for its load/unload endpoints.
# ROUTER_ADMIN_TOKEN=REPLACE_WITH_ROUTER_SECRET
```

Use `node -e "console.log(require('node:crypto').randomBytes(32).toString('hex'))"` to generate OTP_SECRET. Never reuse passwords or commit this file. **Setting `AI_REQUIRE_AUTH=1` deliberately blocks guest users from expensive AI endpoints**; the frontend should offer local pose templates when AI is inaccessible. `AI_MAX_CONCURRENT=34` lets the improved router own its default 32-request GPU queue plus active slots; tune it together with `GPU_MAX_PENDING_REQUESTS`, not independently.

```bash
sudo chown root:poseximi /etc/poseximi/poseximi.env
sudo chmod 0640 /etc/poseximi/poseximi.env
sudo systemd-run --unit=poseximi-migrate --wait --collect \
  -p User=poseximi -p Group=poseximi \
  -p WorkingDirectory=/opt/poseximi \
  -p EnvironmentFile=/etc/poseximi/poseximi.env \
  /usr/bin/npm run db:migrate
```

This transient systemd command loads secret variables without echoing them into a shell command line. Check `journalctl -u poseximi-migrate` if a migration fails.

The SQL migration script is intentionally rerunnable but **does not upgrade incompatible existing table schemas**. Back up the database before schema changes.

## 4. Start persistent Node service

```bash
sudo cp /opt/poseximi/deploy/systemd/poseximi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now poseximi
sudo systemctl status poseximi --no-pager
curl http://127.0.0.1:5500/healthz
curl http://127.0.0.1:5500/readyz
```

`/healthz` checks Node process; `/readyz` checks PostgreSQL. SMTP is checked only when trying to send an OTP. Inspect logs with `sudo journalctl -u poseximi -n 100 --no-pager` (do not paste credentials into public issue reports).

## 5. HTTPS with Nginx

Point a real DNS record to the Debian host. Use the temporary `deploy/nginx/poseximi-http-bootstrap.conf` after replacing hostname. Verify `sudo nginx -t`, then `sudo systemctl reload nginx`. Acquire certificate:

```bash
sudo certbot --nginx -d poseximi.example.org
```

After certificates exist, install `deploy/nginx/poseximi-https.conf` (replace hostname/certificate paths), `sudo nginx -t && sudo systemctl reload nginx`. Browser camera and installable PWA require a **secure context** (HTTPS on a public domain; localhost is permitted for local testing).

The browser, Node gateway and Python AI are intended on one origin: `https://poseximi.example.org`. Do **not** expose port `8001` or PostgreSQL `5432` to the public internet.

## 6. Optional Python AI service (separate from npm)

```bash
sudo apt install -y python3-venv
sudo -u poseximi python3 -m venv /opt/poseximi/.venv
sudo -u poseximi /opt/poseximi/.venv/bin/pip install -r /opt/poseximi/backend/ai/requirements.txt
sudo cp /opt/poseximi/deploy/systemd/poseximi-ai.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now poseximi-ai
curl -s http://127.0.0.1:8001/api/v1/health
```

Running the Python process does **not** guarantee pose generation. The original AI plugin also requires a model router on `ROUTER_URL`, supported models (`SYS1_MODEL`, `VLM_MODEL`, `EMBED_MODEL`, `RERANK_MODEL`), suitable pgvector extensions and populated pose/embedding data. Supply those separately; otherwise the frontend should fall back to local pose presets and surface an understandable error for AI previews.

## 7. Verify

```bash
cd /opt/poseximi
node tests/check-source.mjs
node tests/render-smoke.mjs
node tests/asset-check.mjs
bash deploy/scripts/verify-deployment.sh https://poseximi.example.org
```

For full Node test suite (needs development setup but no real SMTP/DB for mocks), run `npm test` from a development checkout.

**Do not publish until you also test**: real PostgreSQL migrations, OTP delivery with an inbox, signed-in/out cookie behavior behind HTTPS, mobile camera permissions, real AI backend and cross-account gallery behavior. Browsers' IndexedDB galleries are scoped by account ID for UI separation, not encrypted or synchronized with the `user_images` PostgreSQL table. Full private multi-device storage requires a server-managed image API.
