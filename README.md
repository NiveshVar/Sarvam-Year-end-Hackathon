# Shift Fixer

**Multilingual voice-first shift coverage for small textile mills — powered by Sarvam AI.**

Built for the **Sarvam AI Year-End Hackathon** (deadline: 30 December 2026).

**Live demo:** https://shift-fixer.onrender.com  
*(Render free tier — persistent data is stored in Neon PostgreSQL when `DATABASE_URL` is configured. See [Keeping Render Awake](#keeping-render-awake-uptimerobot) below.)*

---

## The Problem & Who It Helps

When a worker in a small textile mill cannot make a shift, the supervisor has to check machine skills, overlapping shifts, rest hours, and rolling 7-day hour limits across workers who speak **Tamil, Hindi, and English** (including code-mixed Tanglish/Hinglish).

**Shift Fixer** solves that single workflow:
- **Workers** log in with phone + PIN on a mobile-first 3-tab app (**Shifts**, **Requests**, **Profile**), switch UI/call language anytime (`English` / `தமிழ்` / `हिन्दी`), view their upcoming shifts, tap **Call agent** for a **live two-way voice call** with **Leave Fixer**, and answer **Incoming calls** from **Shift Fixer** on a full-screen calling interface.
- **Supervisors** log in with PIN, view the shift-by-machine board, **Approve leave** or **Reject leave**, inspect why every candidate was chosen or rejected, review accepted workers' audio and transcripts, and tap **Final confirm** to update the roster.

**Core principle:** AI only understands speech, converses naturally, and translates text. **Pure Python code (`backend/app/scheduler.py`) alone decides eligibility, ranking, and roster updates.** All LLM outputs are strictly validated with Pydantic; silence or unclear input is never treated as `yes`.

---

## End-to-End Workflow

```text
Requested  ->  Leave approved  ->  Calling  ->  Accepted  ->  Confirmed
Branches:      Leave rejected (no roster change)  |  Leave uncovered (no eligible plan left)
```

1. **Worker requests leave (`requested`):** Worker logs in (phone + PIN) and taps **Call agent**. This starts a **live two-way in-app voice call** via `@sarvam/voice-agents-sdk` with the **Leave Fixer** agent (`worker_name`, `language`, `today`, and `upcoming_shifts` injected from the database). When the call ends, the live transcript is validated with Pydantic to pre-fill `{date, shift, reason}` — the worker reviews and taps **Confirm and send**. *(Typed/button fallback is always available.)*
2. **Supervisor reviews:**
   - **Reject leave** sets `rejected` and changes nothing on the roster; the worker sees it immediately.
   - **Approve leave** runs the deterministic Python scheduler and **automatically starts in-app calls (`calling`)** for the best eligible plan.
3. **Replacement answers (`calling`):** While open, the replacement worker's screen polls every 4 seconds and pops up a **full-screen WhatsApp-style Incoming Call overlay** (optional Web Audio ringtone after enabling **Ready for calls**). Tapping **Answer** connects a **live two-way call** with **Shift Fixer**, sharing the date, shift, start–end times, and machine. **Unclear/silence is never `yes`.**
4. **Decline or timeout:** Automatically calls the next eligible plan (never asking the same worker twice). In a 2-person swap, if one worker declines or times out, any partner who already accepted is notified that the request was cancelled. If no eligible plan remains, status becomes **`uncovered`** (**Leave uncovered**).
5. **Swap rule:** Every worker whose assignment changes must accept.
6. **Final confirm (`confirmed`):** Once all required workers accept (`accepted`), the supervisor reviews who accepted (with transcript/audio) and taps **Final confirm**. The backend re-checks **all hard rules atomically** and updates the roster.

- **Backup WhatsApp link:** Kept as a secondary option labeled **Share backup link on WhatsApp** (`wa.me` share link). It is **not** a real phone call.
- **Non-smartphone workers:** Supervisors can record answers on their own device; the audit trail labels those entries **"Confirmed on supervisor device"**.

---

## Hard Scheduling Rules & Ranking (Pure Python)

Never broken — re-checked again at **Final confirm**:
1. Worker must be **active** and **skilled** on the target machine.
2. Not **absent** and not already on an **overlapping shift** (including night shifts crossing midnight, e.g. `22:00 → 06:00`).
3. Meets **minimum rest hours** before and after the shift (configurable demo default: `12h`).
4. Stays within **max rolling 7-day hours** — checks every 7-day window containing the new shift, not just Mon–Sun (configurable demo default: `48h`).
5. No move may leave any machine **understaffed** after the full plan is applied.
6. Never asks a worker who already **declined** or **timed out** for this absence.

**Search order & ranking:**
1. Free qualified worker (direct cover).
2. Otherwise, one-step (2-person) swap: move a qualified on-shift worker to the gap and fill their machine with another eligible worker.
3. Otherwise, report **"Leave uncovered"** with the exact rejection reason for every worker.

Tie-break ranking: **fewest people disturbed → fewest rolling 7-day hours → name**.

*(All limits are configurable demo values, not legal advice.)*

---

## Built-in Demo Scenario (Relative to Today in `Asia/Kolkata`)

Seeded **only when the database is empty** (never auto-reseeded on restart; only the supervisor's confirmed **Reset demo** button resets).

- **10 fictional workers** (4 Hindi-speaking: Manoj, Priya, Amit, Sunita; **Sunita** has no smartphone), **4 machines** (`Carding 1`, `Ring Frame 1`, `Winding 1`, `Loom 1`), **3 shifts** (`Morning 06:00–14:00`, `Afternoon 14:00–22:00`, `Night 22:00–06:00`).
- Demo absence is on **tomorrow's Morning shift (`06:00–14:00`)**:
  - **Ravi** (`ta`, `Ring Frame 1`) requests leave → Supervisor taps **Approve leave**.
  - App calls **Kumar** (`ta`, only free qualified replacement for `Ring Frame 1`).
  - If **Kumar** says **No**, the app automatically calls the swap: **Selvi** (`ta`, `Winding 1 → Ring Frame 1`) **and** **Manoj** (`hi`, free → `Winding 1`). *(Manoj is trained on `Winding 1` only, so Selvi shifts to `Ring Frame 1` and Manoj fills `Winding 1` — both must accept.)*
  - Supervisor reviews accepted replies and taps **Final confirm**.

*(Note: Requesting leave for a date with no assigned shift logs `absence_no_assignment_to_cover` and confirms without calling anyone.)*

---

## Architecture

```mermaid
flowchart TD
    W["Worker Mobile Browser (360px, Phone + PIN)"] -->|"Shifts / Requests / Profile + 4s poll"| API["FastAPI Backend (Single Deployment)"]
    W -->|"Signed-URL Proxy (Auth + Allowlist, No Key in Browser)"| PROXY["/api/sarvam/.../url"]
    PROXY -->|"X-API-Key (server-side only)"| SAMVAAD["Sarvam Voice Agents (Samvaad App Runtime)"]
    W <-->|"Real-time 16kHz PCM WebSocket"| SAMVAAD
    S["Supervisor Browser (PIN Login)"] -->|"Approve/Reject leave, Final confirm, Audit"| API
    API --> SPA["React + TypeScript + Tailwind (frontend/dist, no-cache index.html)"]
    API --> DB["Neon PostgreSQL (SSL) / SQLite Local Fallback"]
    DB --> AUDIO["Voice Clips Stored in DB (BYTEA / BLOB)"]
    API --> SCHED["scheduler.py (Pure Python Hard Rules)"]
    API --> STT["Sarvam saaras:v4 (Fallback STT)"]
    API --> LLM["Sarvam sarvam-105b (Pydantic Extraction)"]
    API --> TR["Sarvam sarvam-translate:v1 (Supervisor Translation)"]
    API --> TTS["Sarvam bulbul:v4-flash (Fallback TTS)"]
    API -.->|"Optional PSTN, hidden unless configured"| PSTN["Samvaad Outbounds (TEST_CALL_NUMBER only)"]
```

---

## Which Sarvam Product Does What (and Where in the Code)

| Sarvam Product | Model / Endpoint | Purpose | Code Location |
| --- | --- | --- | --- |
| **Voice Agents Web SDK** (Samvaad) | `@sarvam/voice-agents-sdk@0.0.42` + `/api/app-runtime/.../url` | Live two-way in-app calls for **Leave Fixer** (apply leave) and **Shift Fixer** (incoming cover call); backend proxy injects `X-API-Key` | [LiveCallPanel.tsx](frontend/src/components/LiveCallPanel.tsx), [live_calls.py](backend/app/routers/live_calls.py) |
| **Saaras** (STT) | `saaras:v4` · `POST /speech-to-text` | Fallback voice-clip transcription in Tamil, Hindi, English, and code-mixed speech | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py) |
| **Sarvam 105B** (LLM) | `sarvam-105b` · `POST /v2/chat/completions` | Extracts `{date_iso, shift_id, reason}` and classifies `yes \| no \| unclear` with strict Pydantic validation | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py), [live_calls.py](backend/app/routers/live_calls.py) |
| **Sarvam Translate** | `sarvam-translate:v1` · `POST /translate` (`mode: "formal"`) | Translates worker transcripts into supervisor UI language and caches per language | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py) |
| **Bulbul** (TTS) | `bulbul:v4-flash` · `POST /text-to-speech` (`mp3`) | Read-back confirmation, repeat-back, and localized backup cover prompts | [sarvam.py](backend/app/sarvam.py), [languages.json](locales/languages.json) |
| **Voice Agents PSTN** *(optional)* | Outbounds API (`X-API-Key`) | Hidden unless fully configured; always dials `TEST_CALL_NUMBER`, never a worker's stored phone; supports `Sarvam-Signature` HMAC webhooks | [voice_agent.py](backend/app/voice_agent.py), [routers/voice_agent.py](backend/app/routers/voice_agent.py) |

Verified `bulbul:v4-flash` speakers in [languages.json](locales/languages.json):
- English (`en-IN`): `aparna_en_companion`
- Tamil (`ta-IN`): `nila_ta_customer`
- Hindi (`hi-IN`): `aparna_hi_customer`

---

## Supported Languages & Extensibility

- **Tamil (`ta`), Hindi (`hi`), and English (`en`)** — including code-mixed speech.
- Language switcher available on **Login**, **Supervisor**, and **all Worker pages** (`WorkerHome`, `MyShift`, `CoverRequest`) — and the selected language is passed straight into live voice agent calls (`?lang=`).
- All shifts, machines, and statuses are stored as **language-neutral IDs** and translated only for display via [locales/en.json](locales/en.json), [locales/ta.json](locales/ta.json), and [locales/hi.json](locales/hi.json). Exact key parity is enforced by pytest.
- Fonts: **Noto Sans**, **Noto Sans Tamil**, **Noto Sans Devanagari**.
- Adding a new language requires only adding an entry in [locales/languages.json](locales/languages.json) and a matching `locales/<code>.json` file.

---

## UI & Accessibility

Clean, calm, industrial design — mobile-first (360px friendly):
- Palette: `#F7F6F2` background, `#FFFFFF` surface, `#1F2933` text, `#1F3A5F` primary indigo, `#D9D6CE` border; status only `#2E7D4F` (ok), `#B7791F` (warn), `#B03A2E` (danger) — **always paired with text labels**.
- No gradients, glow, emojis, or decorative animations; crisp inline SVG icons.
- Minimum `48px` touch targets on buttons and form controls.
- Full-screen **WhatsApp-style Incoming Call overlay** (Shift Fixer details + circular green Answer / red Decline) and **Active Call screen** (live `mm:ss` timer, status badge, chat-bubble live transcript, circular Mute / End call).
- **No-cache `index.html` header** (`Cache-Control: no-store, no-cache, must-revalidate`) prevents stale SPA bundles after deploys.

---

## Security & Database

- **No secrets in browser code:** `@sarvam/voice-agents-sdk` runs with `apiKey: ""` and `baseUrl: "/api/sarvam/"`. Our FastAPI proxy requires a valid worker Bearer token, allowlists only the configured org/workspace/two app IDs, and injects `X-API-Key` server-side.
- **Neon PostgreSQL (SSL):** `postgres://` and `postgresql://` auto-normalize to `postgresql+psycopg://` with `sslmode=require`. Tests always use isolated temporary SQLite databases and **never** connect to or reset Neon.
- **Voice clips stored in DB:** All leave-request and replacement-reply audio clips live in PostgreSQL `BYTEA` / SQLite `BLOB`, never on disk.
- **Auth & protection:** Supervisor PIN + Worker phone/PIN (salted `hashlib.scrypt`), rate-limited per IP/identifier, strict role isolation, expiring/revocable links, and `SecretRedactionFilter` scrubbing webhook secrets from logs.
- **Seed once:** Startup seeds only when the database is empty. Production startup fails fast if `SUPERVISOR_PIN`, `SESSION_SECRET`, or `PUBLIC_BASE_URL` are missing or left as defaults.

---

## Local Setup & Tests

```bash
cp .env.example .env
# Fill in local env vars (never commit .env). Leave DATABASE_URL as SQLite for local dev.

pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

Run the full test suite (isolated SQLite, never Neon):
```bash
python -m pytest backend/tests -v
```
Current suite: **43 passing tests** covering locale key parity, auth & rate limiting, worker access control, all hard rules, overnight night shifts, rolling 7-day windows, reject leave, `no` / timeout → auto-call next plan → `uncovered`, swaps (both accept), atomic **Final confirm**, Neon URL normalization, DB-stored audio persistence, no-cache SPA header, live-call signed-URL proxy (auth/allowlist/no key leak), live-call config & `upcoming_shifts`, strict transcript extraction, `Sarvam-Signature` HMAC webhook verification, mocked `ta`/`hi`/`en` voice flows, `TEST_CALL_NUMBER` guard, and webhook secret log redaction.

---

## Render Deployment & Environment Variables (Names Only)

Configure these in **Render → Environment** (never commit real values):

| Group | Variable Names |
| --- | --- |
| **Core (required)** | `APP_ENV`, `DATABASE_URL`, `SUPERVISOR_PIN`, `DEMO_WORKER_PIN`, `SESSION_SECRET`, `PUBLIC_BASE_URL` *(or auto `RENDER_EXTERNAL_URL`)*, `SARVAM_API_KEY` |
| **Live In-App Voice Agents** | `SARVAM_VA_API_KEY`, `SARVAM_VA_ORG_ID`, `SARVAM_VA_WORKSPACE_ID`, `SARVAM_VA_APP_ID`, `SARVAM_VA_APP_VERSION`, `SARVAM_VA_LEAVE_APP_ID`, `SARVAM_VA_LEAVE_APP_VERSION` |
| **Optional PSTN / Webhooks** | `SARVAM_VA_CONNECTION_ID`, `SARVAM_VA_AGENT_PHONE`, `SARVAM_VA_WEBHOOK_SECRET`, `TEST_CALL_NUMBER` |

### Keeping Render Awake (UptimeRobot)
Render free tier sleeps after inactivity. To keep the demo warm:
- **Monitor Type:** `HTTP(s)`
- **URL:** `https://shift-fixer.onrender.com/api/health`
- **Interval:** `5 minutes`
- **HTTP Method:** **`GET`** *(returns `200 {"status":"ok"}` with no DB writes; `HEAD` returns `405`)*

---

## Honest Limits & Verification Status

- **Verified live:**
  - Live **Leave Fixer** two-way in-app voice call (Tamil/Tanglish) on deployed Render site, creating a leave request routed to Supervisor.
  - Signed WebSocket URL generation (`wss://`) verified live against both `SARVAM_VA_APP_ID` and `SARVAM_VA_LEAVE_APP_ID`.
  - Earlier live round-trips across `ta`, `hi`, and `en` with synthesized MP3 audio (`bulbul:v4-flash` → `saaras:v4` → `sarvam-105b` → `sarvam-translate:v1`).
- **Pending prompt update in Sarvam Console:**
  - Backend now passes `upcoming_shifts` and `today` into **Leave Fixer**, but the frozen Leave Fixer agent prompt in Samvaad still needs updating and committing to a new version (and matching `SARVAM_VA_LEAVE_APP_VERSION`) so the agent can answer *"Do I have a shift tomorrow?"* during the call.
- **In-app calls require an open tab:** Incoming calls poll every 4 seconds while the worker's browser tab is open; they are **not** background push notifications or real PSTN calls.
- **Real PSTN outbound calls (Samvaad) are NOT live-tested** (mocked contract tests only; button stays hidden unless all PSTN vars and `TEST_CALL_NUMBER` are configured).
- **Harmless SDK console warning:** `@sarvam/voice-agents-sdk@0.0.42` logs `[SDK] Unknown server message type: server.event.transcription` while still forwarding transcripts to `transcriptCallback`.
- **Swap scope:** Searches direct cover and 1-step (2-person) swaps only, not 3+ person chains.
- **Fictional data:** All seeded workers, machines, shifts, limits, and phone numbers are synthetic demo data.
