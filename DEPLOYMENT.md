# Deployment guide

## Local Docker (optional)

Docker is not required for normal Python development. If Docker is installed:

```bash
docker build -t pulsewatch .
docker volume create pulsewatch-data
docker run --rm -p 8000:8000 -v pulsewatch-data:/data --env-file .env pulsewatch
```

Copy .env.example to .env before running. Use development mode for HTTP on localhost. Stop the Python process first if it already uses port 8000.

## Hosted single-instance deployment

The Dockerfile serves API, scheduler, email worker and dashboard together. Any hosting platform with an always-on Docker web service, outbound HTTP/HTTPS and SMTP, and a persistent volume can run it. Use HTTPS with APP_ENV=production. Run one instance and one Uvicorn worker, because scheduling and per-monitor locks are process-local.

### Render example

1. Push the project root to GitHub and confirm the tests workflow passes.
2. Create a Render Web Service connected to the repository, using Docker as its runtime and the default Dockerfile. Use a paid always-on plan with a persistent disk for reliable monitoring.
3. Mount a persistent disk at /data. Configure DB_PATH=/data/pulsewatch_v2.db. Keep the disk backed up.
4. Set APP_ENV=production, ALLOW_REGISTRATION=true, REGISTRATION_KEY to a long random invite secret, and configure ALLOWED_HOSTS for the intended endpoints.
5. Configure SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD and SMTP_FROM as environment variables in the host dashboard. Keep all secrets out of the repository.
6. Set the HTTP health-check path to /api/health. The Dockerfile reads the host's PORT variable.
7. Deploy. Use the resulting HTTPS URL, register an account with the invite key, verify email, and test a successful and failing endpoint. Record the URL and screenshots in your README.
8. For a restricted recruiter demo, provide a dedicated demo account privately or invite the recruiter via a registration key; do not publish your main password or the SMTP credentials.

Render's free web service can sleep, has ephemeral storage, and blocks standard outgoing SMTP ports. It is only suitable for a temporary UI demo, not persistent monitoring or SMTP. A paid plan with a disk allows the SQLite file to persist; confirm SMTP connectivity and pricing before choosing a plan. If you specifically need a permanent free deployment, investigate managed database and email API alternatives instead; this package has not implemented those integrations.

Provider documentation:
- https://render.com/docs/docker
- https://render.com/docs/web-services
- https://render.com/docs/disks
- https://render.com/docs/free

## Deployment acceptance checks

- Live HTTPS dashboard opens and a new account can sign in.
- An API check appears without clicking Check.
- Changing an interval persists after refresh.
- Two accounts cannot access each other's monitors.
- Verified recipient receives a first outage alert and an eventual recovery alert.
- Dashboard data survives a service restart.
- GitHub Actions reports success.
- The public README includes only real screenshots and verified links.

No hosting provider or external GitHub account was connected when this source package was produced.
