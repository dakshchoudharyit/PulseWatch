# PulseWatch
[Live Demo](https://pulsewatch-sa2w.onrender.com)
**API Monitoring & Uptime Tracker**

PulseWatch is a self-hosted monitoring platform for public HTTP APIs. It performs scheduled health checks, tracks uptime and response latency, and sends email notifications when endpoints fail or recover.

## Tech stack

| Layer | Technology |
| --- | --- |
| Backend | Python, FastAPI |
| Frontend | HTML, CSS, JavaScript |
| Database | SQLite |
| Scheduling | AsyncIO |
| Notifications | SMTP over TLS |
| Testing | unittest, FastAPI TestClient |
| Deployment | Docker, GitHub Actions CI |

## Features

- Separate user accounts with password hashing and expiring server-side sessions.
- Private endpoint management: create, edit, delete, and manually check APIs.
- Automatic scheduled HTTP checks with bounded concurrency and stored results.
- Uptime and average response time, recent status timeline, and a latency graph.
- Outage/recovery event history, email address verification, SMTP delivery and retry.
- Docker packaging and a GitHub Actions workflow for automated checks.

## Architecture

```mermaid
flowchart LR
    Browser[Dashboard] <-->|HTTP / session cookie| API[FastAPI REST API]
    API <--> DB[(SQLite: accounts, monitors, checks, alerts)]
    Scheduler[AsyncIO scheduler] --> Probe[HTTP checker]
    Probe --> Target[Approved public API]
    Probe --> DB
    Queue[Alert worker] <-->|Persistent outbox| DB
    Queue --> SMTP[SMTP email service]
```

One server process serves the dashboard and REST API, schedules periodic checks and polls a durable notification outbox. Blocking network calls run in worker threads. Per-monitor locks avoid overlapping checks; scheduled checks are batched in groups of five. Database queries are scoped to each account.

### Project structure

```text
pulsewatch/
├── main.py              REST API, database, scheduling, alert queue
├── auth.py              password hashing and session tokens
├── monitor.py           HTTP checks and URL restrictions
├── mailer.py            SMTP over TLS
├── static/              responsive dashboard and latency graph
├── tests/               automated tests
├── .github/workflows/   CI workflow
├── Dockerfile
├── .env.example
├── requirements.txt
├── requirements-dev.txt
└── DEPLOYMENT.md
```

## Getting started

Use Python 3.12 or a compatible version and run the commands from the repository root.

### Windows (Command Prompt)

```cmd
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

### Linux or macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

- Dashboard: http://127.0.0.1:8000
- Interactive API documentation: http://127.0.0.1:8000/docs

Create an account with an email address and a password containing at least eight characters. The SQLite database is initialized automatically.

## Usage

1. Add **JSONPlaceholder API** with URL `https://jsonplaceholder.typicode.com/posts/1`, interval 60 seconds.
2. Add **Failure Test** with URL `https://httpbin.org/status/503`.
3. Wait for automatic checks, or click **Check**. Inspect the status timeline.
4. Click **Graph** to see the most recent response times.
5. Click **Edit** to change name or interval; changing URL discards existing history after confirmation.
6. Inspect the outage event in **Alert activity**. If email is not configured, the event is logged but the email is skipped.
7. Create a separate account to confirm that monitors and alerts are account-specific.

Network availability and real API responses may vary; HTTP 2xx is successful, and non-2xx or network failures count as downtime.

## Email notifications

Configure an SMTP provider account that allows SMTP submission using TLS. Obtain the SMTP hostname, port, credentials (often a provider-specific app password), and a permitted sender address. Use a dedicated sender account for this project; don't share or commit credentials.

For example, configure these environment variables in Windows Command Prompt before starting the server:

```cmd
set "SMTP_HOST=YOUR_SMTP_HOST"
set "SMTP_PORT=587"
set "SMTP_USER=YOUR_SMTP_USERNAME"
set "SMTP_PASSWORD=YOUR_SMTP_PASSWORD"
set "SMTP_FROM=YOUR_VERIFIED_SENDER"
python -m uvicorn main:app --reload
```

Port 587 uses STARTTLS; port 465 uses implicit TLS. Plaintext SMTP is not supported. Values entered with set are available only in that terminal. For Docker, copy .env.example to .env and fill in the SMTP settings. Dotenv files are not automatically loaded by direct Python execution.

After restart:
1. Sign in, click **Account**, then **Send verification email**.
2. Copy the code from your inbox, paste it into the verification field, and click **Verify email**.
3. Add a new failure-test monitor after verification. A first failed check creates an outage email; subsequent failed checks don't send duplicate emails.
4. Recovery email is queued when a previously failing endpoint succeeds again.

Alert states: queued (awaiting delivery), sent (accepted by SMTP server), failed (three unsuccessful attempts), skipped (unverified email, disabled alert, missing SMTP or hourly limit). SMTP acceptance is not a guarantee of inbox delivery. Verification emails are sent on demand, not included in the alert queue.

## Configuration

| Name | Default | Purpose |
| --- | --- | --- |
| APP_ENV | development | Set production on HTTPS hosting to use Secure cookies and restricted signup |
| ALLOW_REGISTRATION | true | Set false to close signup |
| REGISTRATION_KEY | empty | Shared invite key; required to open signup in production |
| ALLOWED_HOSTS | example.com,httpbin.org,jsonplaceholder.typicode.com | Comma-separated public host allowlist |
| DB_PATH | pulsewatch_v2.db locally | Persistent SQLite file path |
| SMTP_HOST / SMTP_FROM | unset | SMTP settings enable email delivery |
| SMTP_PORT | 587 | Uses STARTTLS (465 uses implicit TLS) |
| SMTP_USER / SMTP_PASSWORD | unset | SMTP credentials |
| PORT | 8000 in Docker | Listen port |

## REST API

The Swagger documentation is at /docs. Authenticated write requests include the header X-PulseWatch-Request: 1 and a valid session cookie.

| Method | Path | Description |
| --- | --- | --- |
| GET | /api/health | Application health |
| POST | /api/auth/register | Register |
| POST | /api/auth/login | Start a session |
| GET | /api/auth/me | Current account |
| POST | /api/auth/logout | End session |
| POST | /api/auth/send-verification | Send verification code |
| POST | /api/auth/verify | Verify email |
| GET | /api/monitors | List user-owned monitors |
| POST | /api/monitors | Create monitor |
| PUT | /api/monitors/{id} | Edit monitor |
| POST | /api/monitors/{id}/check | Manual health check |
| DELETE | /api/monitors/{id} | Delete monitor |
| GET | /api/alerts | User's alert events |

## Automated tests

```cmd
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
node --check static/app.js
```

The ten backend tests cover registration/login/logout, hashed passwords, request protection, private monitor ownership, CRUD, status transitions, email verification, SMTP retries, scheduling, metrics and URL restrictions. External API and SMTP outcomes in tests are mocked. Node is optional for local use; CI uses it for JavaScript syntax checks.

## Deployment

PulseWatch includes a Dockerfile and a deployment guide. Run a single always-on instance with persistent storage and HTTPS, configure the production environment variables, and set the health-check path to `/api/health`.

See [DEPLOYMENT.md](DEPLOYMENT.md) for Docker and hosting instructions.

## Continuous integration

The GitHub Actions workflow runs the Python test suite and JavaScript syntax validation on pushes and pull requests.

## Implementation details and limitations

- HTTP health checks only target approved public hostnames and standard ports. The code rejects non-global DNS results, connects to a validated IP, verifies HTTPS certificates and does not follow redirects. The server makes outbound requests only to hosts configured by its operator. Do not add sensitive internal services or credentials to monitor URLs.
- Passwords use salted PBKDF2-SHA256 (600,000 iterations); session tokens are random and stored as SHA-256 hashes. Cookies are HTTP-only, SameSite Strict and expire in seven days. Secure cookies require HTTPS in production. Mutations require a custom header to prevent cross-origin form submissions; CORS is not enabled.
- Limits: 10 monitors per account, 50 monitors total, 100 accounts, 15-second manual-check cooldown, 60-second minimum scheduled interval, and 10 email events per account per hour. Polling time and delivery retries are approximate.
- Up to 500 checks per monitor are retained. Uptime = successful retained checks / all retained checks × 100. Overall uptime is the mean across monitors with checks. Latency measures elapsed time until response headers (including DNS and connection); average latency includes only successful checks. The graph shows the latest 48 checks in chronological order, with failures marked red. It is indexed by check, not elapsed wall-clock time.
- Single-process, single-instance design using SQLite. No missed-check replay or production-scale reliability guarantees. SMTP delivery can occasionally duplicate after a process interruption; a robust distributed system would need transactional claiming, leases and idempotent delivery.
- Signup uses an operator-controlled invite key for production. Email verification gates email notifications, not sign-in. Password reset, MFA, account deletion, larger-scale workers, PostgreSQL and external queues are future improvements.
