# PoseXimi v17 — Live upload AI validation & similarity inference fixes

**Based on PoseXimi v16.** For setup on Debian, see `deploy/DEBIAN_DEPLOY.md` and for the AI changes see `deploy/AI_PIPELINE_V17.md`.

Run `npm ci`, `npm run check`, `npm test`, and `npm start`. Run `pm2 restart poseximi --update-env` and `pm2 restart poseximi-ai --update-env` after upgrading. Use the documented Nginx HTTPS reverse proxy.

# PoseXimi v16 — Debian/npm security and deployment hardening

**Production instructions:** [deploy/DEBIAN_DEPLOY.md](deploy/DEBIAN_DEPLOY.md)  
**Changes and unresolved risks:** [SECURITY_AUDIT_V16.md](SECURITY_AUDIT_V16.md)  
**Local Node tests:** `npm test` and `npm run check`

> This package runs the Node frontend and PostgreSQL/SMTP backend together. Real AI requires the separate Python model service, populated pose data, and configured inference services. Do not publicly deploy without testing actual PostgreSQL, SMTP, HTTPS and image access controls.

---

# tdtt-project — PoseXimi v2.1

Frontend PWA nằm trong `PoseXimi_v2.1/`.

**Backend PostgreSQL & email OTP:** xem [BACKEND_SETUP.md](PoseXimi_v2.1/BACKEND_SETUP.md).

Chạy trong thư mục `PoseXimi_v2.1`: `npm install` → cấu hình `.env` từ `.env.example` → `npm run db:migrate` → `npm start`.

Các bảng SQL được tách thành 6 file trong `PoseXimi_v2.1/backend/sql/`.
