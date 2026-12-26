# Shift Fixer

**Multilingual voice-first shift coverage for small textile mills.**

Built for the Sarvam AI Year-End Hackathon (deadline: 30 December 2026).

**Live demo:** https://shift-fixer.onrender.com *(Render free tier — may take 30–60s to wake up; persistent data lives in Neon PostgreSQL when `DATABASE_URL` is configured)*

---

## The Problem & Who It Helps

In a small textile mill, when a worker cannot attend a shift, the supervisor has to scramble to check machine skills, rest hours, and rolling 7-day hour limits across workers speaking **Tamil, Hindi, and English**.

**Shift Fixer** solves that single workflow:
- **Workers** log in with phone + PIN, view their shifts and leave status, tap **Ready for calls**, and tap **Call agent** to report a leave request in their language (today, tomorrow, day after, or a date).
- **Supervisors** log in with PIN, **Approve leave** or **Reject leave**, watch in-app calls go out automatically in eligibility order, listen to and read accepted workers' replies, and tap **Final confirm** to update the roster.

---

## End-to-End Flow

```text
Requested -> Leave approved -> Calling -> Accepted -> Confirmed
Branches: Leave rejected (changes nothing) | Leave uncovered (no eligible plan left)
```

1. **Worker logs in (phone + PIN)** and taps **Call agent** (or uses the typed form). The agent knows who they are from login, resolves today / tomorrow / day after / explicit date in `Asia/Kolkata`, asks for missing fields, reads back, and submits only after confirmation (`requested`).
2. **Supervisor taps Approve leave or Reject leave.**
   - **Reject leave** sets `rejected` and changes nothing on the roster; the worker sees it immediately.
   - **Approve leave** runs the pure Python scheduler (`backend/app/scheduler.py`) and **automatically starts an in-app call** (`calling`) for the best eligible plan.
3. **Replacement worker** gets an **Incoming call** screen (4-second polling while the page is open, optional ringtone after tapping **Ready for calls**), hears date, shift, start–end time, and machine in their language, and answers **yes** or **no** by voice or button. **Unclear is never yes.** Voice reply audio + transcript are stored in the database.
4. **On `no` or timeout**, the app automatically calls the next eligible plan (never asking the same worker twice). If none remain, status becomes **`uncovered`** (**Leave uncovered**).
5. **Swap rule:** Both workers in a one-step swap must say **yes**.
6. **Final confirm:** Once all required workers accept (`accepted`), the supervisor reviews who accepted (with playable audio + text transcript) and taps **Final confirm**. Backend re-checks all hard rules atomically and updates the roster (`confirmed`).

- **Backup WhatsApp link:** Kept as a secondary option labeled **Share backup link on WhatsApp** (`wa.me` share link). It is **not** a real phone call.

### Built-in Demo Scenario (Relative to Today in `Asia/Kolkata`)
Seeded **only when the database is empty** (never auto-reseeded; only the supervisor's confirmed **Reset demo** button resets). Demo absence is on tomorrow's morning shift:
- **10 fictional workers** (4 Hindi-speaking, including **Sunita** with no smartphone), **4 machines**, **3 shifts** (including midnight-crossing night shift).
- **Ravi** (`ta`) requests leave on `Ring Frame 1` → Supervisor approves leave → system calls **Kumar** (`ta`) first → Kumar says `no` → system automatically calls swap **Selvi** (`ta`, `Winding 1` → `Ring Frame 1`) + **Manoj** (`hi`, free → `Winding 1`) → both say `yes` → supervisor reviews audio/text and taps **Final confirm**.

---

## Architecture

```mermaid
flowchart TD
    W["Worker Mobile Browser (360px, Phone + PIN)"] -->|"Call agent / Incoming call / 4s poll"| API["FastAPI Backend (Single Deployment)"]
    S["Supervisor Browser (PIN Login)"] -->|"Approve/Reject leave / Final confirm / Audit"| API
    API --> SPA["React + TypeScript + Tailwind (frontend/dist)"]
    API --> DB["Neon PostgreSQL (SSL) / SQLite Local Fallback"]
    DB --> AUDIO["Voice Clips Stored in DB (BYTEA / BLOB)"]
    API --> SCHED["scheduler.py (Pure Python Hard Rules)"]
    API --> STT["Sarvam saaras:v4 (STT)"]
    API --> LLM["Sarvam sarvam-105b (Pydantic Extraction)"]
    API --> TR["Sarvam sarvam-translate:v1 (Supervisor Translation)"]
    API --> TTS["Sarvam bulbul:v4-flash (TTS Prompts & Read-Back)"]
    API -.->|"Optional, hidden unless configured"| VA["Sarvam Voice Agents (Samvaad PSTN)"]
```

---

## Which Sarvam Product Does What (and Where in the Code)

| Sarvam Product | Model / Endpoint | Purpose | Code Location |
| --- | --- | --- | --- |
| **Saaras** (STT) | `saaras:v4` · `POST /speech-to-text` | Transcribes worker leave clips and in-app yes/no answers; auto-detects language | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py) |
| **Sarvam 105B** (LLM) | `sarvam-105b` · `POST /v2/chat/completions` | Extracts `{date_iso, shift_id, reason}` (incl. today / tomorrow / day after) and classifies `yes \| no \| unclear`; validated with Pydantic | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py) |
| **Sarvam Translate** | `sarvam-translate:v1` · `POST /translate` (`mode: "formal"`) | Translates original transcript into supervisor UI language and caches per language | [sarvam.py](backend/app/sarvam.py), [voice.py](backend/app/routers/voice.py) |
| **Bulbul** (TTS) | `bulbul:v4-flash` · `POST /text-to-speech` (`mp3`) | Read-back confirmation, repeat-back, and localized cover call prompts | [sarvam.py](backend/app/sarvam.py), [languages.json](locales/languages.json) |
| **Voice Agents (Samvaad)** *(optional)* | Outbounds API (`X-API-Key`) | Real PSTN calls restricted to `TEST_CALL_NUMBER`; button hidden unless configured | [voice_agent.py](backend/app/voice_agent.py), [routers/voice_agent.py](backend/app/routers/voice_agent.py) |

Verified `bulbul:v4-flash` speakers in [languages.json](locales/languages.json):
- English (`en-IN`): `aparna_en_companion`
- Tamil (`ta-IN`): `nila_ta_customer`
- Hindi (`hi-IN`): `aparna_hi_customer`

---

## Security & Database

- **Neon PostgreSQL (SSL):** Set `DATABASE_URL` to your Neon Postgres connection string (`postgres://` and `postgresql://` auto-normalize to `postgresql+psycopg://` with `sslmode=require`). Tests always use temporary SQLite databases and never connect to Neon.
- **Voice clips stored in DB:** All leave-request and replacement-reply audio clips are stored in PostgreSQL `BYTEA` / SQLite `BLOB`, not on disk.
- **Seed once:** Startup seeds only when the database is empty. Data is never auto-reseeded or deleted; only the supervisor's confirmed **Reset demo** button resets.
- **Auth:** Supervisor PIN and Worker phone + PIN (hashed with salted `hashlib.scrypt`), rate-limited per IP/identifier, strict role isolation (workers can only see and act on their own data).

---

## Local Setup & Tests

```bash
cp .env.example .env
# Set SUPERVISOR_PIN, DEMO_WORKER_PIN, SESSION_SECRET, and SARVAM_API_KEY
# Leave DATABASE_URL as SQLite for local dev, or point to your Postgres URL

pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

Run tests (always isolated SQLite, never Neon):
```bash
python -m pytest backend/tests -v
```
Current suite: **39 passing tests** covering login, PIN hashing & rate limiting, worker access control, all hard rules, midnight-crossing night shifts, rolling 7-day windows, reject leave, `no` / timeout → auto-call next eligible plan → `uncovered`, swap (both must accept), Final confirm re-check, Neon URL normalization, DB-stored audio & persistence across restart, mocked `ta`/`hi`/`en` voice flows, invalid LLM rejection, `TEST_CALL_NUMBER` guard, and webhook secret log redaction.

### Render Deployment Environment Variables (Names Only)
- Required: `APP_ENV`, `DATABASE_URL` (Neon Postgres), `SUPERVISOR_PIN`, `DEMO_WORKER_PIN`, `SESSION_SECRET`, `SARVAM_API_KEY`
- Auto / optional: `PUBLIC_BASE_URL` (falls back to Render's `RENDER_EXTERNAL_URL`)
- Optional for hidden real phone calling: `SARVAM_VA_API_KEY`, `SARVAM_VA_ORG_ID`, `SARVAM_VA_WORKSPACE_ID`, `SARVAM_VA_APP_ID`, `SARVAM_VA_APP_VERSION`, `SARVAM_VA_CONNECTION_ID`, `SARVAM_VA_AGENT_PHONE`, `SARVAM_VA_WEBHOOK_SECRET`, `TEST_CALL_NUMBER`

---

## Honest Limits

- **In-app calls work only while the worker's page is open.** They are browser-based voice screens with a Web Audio ringtone after tapping **Ready for calls** — **not** real phone calls or push notifications.
- **Real outbound phone calls (Samvaad) are NOT live-tested** (mocked OpenAPI contract tests only; button stays hidden unless all `SARVAM_VA_*` vars and `TEST_CALL_NUMBER` are set).
- **Not tested on a real phone yet:** physical 360px screen wrapping, phone `MediaRecorder` codecs (Android Chrome `audio/webm` / iOS Safari `audio/mp4`), Web Audio ringtone playback on mobile speakers, and human code-mixed Tanglish/Hinglish speech.
- **Live Sarvam API test scope:** Verified live round-trips in Tamil, Hindi, and English with synthesized MP3 audio (`bulbul:v4-flash` → `saaras:v4` → `sarvam-105b` → `sarvam-translate:v1`).
- **Demo limits & fictional data:** Rest/weekly/timeout limits are configurable demo values, not legal advice. All seeded people and phone numbers are synthetic.
