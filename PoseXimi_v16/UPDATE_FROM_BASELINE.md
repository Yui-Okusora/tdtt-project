# Update from the supplied `tdtt-project-khoapham0112.zip`

Use the **Full Source** ZIP for a clean Debian deployment. The **Update Only** ZIP contains only new/changed source files relative to that uploaded archive. Back up or commit your changes before applying it.

1. Extract the update ZIP into your project folder (where `server.mjs` and `package.json` exist), allowing overwrites.
2. Do not copy an existing `.env` over your secrets; deployment config is at `deploy/DEBIAN_DEPLOY.md`.
3. Run `npm ci` (with internet or npm cache), `npm test`, `npm run check`.
4. Set environment variables, migrate PostgreSQL, and run `npm start` under systemd.
5. Refresh the installed PWA: Update service worker, then reload. Do not clear site data without backing up offline photos.

**Attention**: local galleries now use account-specific IndexedDB names. Legacy browser albums are not erased, but old unscoped galleries are not automatically shown for another user. This avoids old cross-account mixing; plan explicit user-owned migrations after adding server photo storage.

No live PostgreSQL, SMTP, Nginx cert, or AI model is bundled. The optional AI service must be separately provisioned.
