# Shift Fixer

**Multilingual voice-first shift coverage for small textile mills.**

Built for the Sarvam AI Year-End Hackathon (deadline: 30 December 2026).

**Live demo:** https://shift-fixer.onrender.com *(Render free tier — may take 30–60 seconds to wake up; demo data may reset on restart)*

---

## The Problem & Who It Helps

In a small textile mill, when a worker cannot make an upcoming shift, the supervisor usually scrambles through phone calls and chats to check who is trained on that machine, who has had enough rest, and who is already near weekly hour limits — often across workers speaking **Tamil, Hindi, and English**.

**Shift Fixer** solves that single workflow:
- **Mill workers** report an absence by voice (up to 30 seconds) or typed fallback in their preferred language via an expiring, revocable link — no login required.
- **Mill supervisors** see a conflict-free replacement plan (direct cover or 1-step swap) computed by deterministic Python rules, approve outreach once, monitor replies automatically, and handle non-smartphone workers directly on their device.

---

## End-to-End Flow

```text
Worker voice / form
  -> Deterministic plan (awaiting plan approval)
  -> Supervisor approves plan to contact workers
  -> Replacement answers (call, WhatsApp link, in-app voice yes/no, or supervisor device)
  -> Hard rules re-checked -> Roster auto-confirms (no second approval)
```

- **Strict AI boundary:** LLMs only understand speech/language and translate text. **Pure Python (`backend/app/scheduler.py`)** alone decides eligibility, ranking, and schedules.
- **Before supervisor approval:** Outbound calls, WhatsApp share links, worker cover links, and supervisor-device replies are all blocked.
- **On `yes` from all required workers:** Hard rules are re-verified atomically inside one DB transaction (catching competing absences), and the roster updates automatically.
- **On `no` or timeout:** Accepted swap partners are cancelled and flagged for notification. The app **never auto-replans** — the supervisor chooses **Find another worker** or **Grant leave without cover**. Silence is never treated as yes.

### Built-in Demo Scenario (Relative to Today in `Asia/Kolkata`)
Seeded with **10 fictional workers** (4 Hindi-speaking, including 1 without a smartphone), **4 machines**, and **3 shifts** (including a midnight-crossing night shift). Demo absence is always placed on **tomorrow's morning shift**:
1. **Ravi** (Tamil) reports absent from `Ring Frame 1`.
2. **Kumar** (Tamil) is the only free qualified direct replacement (**Karthik** hits the 48h rolling 7-day limit; **Sunita** has 0h rest after last night's shift; **Priya** and **Amit** have 0h rest before afternoon).
3. Supervisor approves the plan → Kumar declines → status becomes **Needs supervisor choice**.
4. Supervisor clicks **Find another worker** → app proposes a 1-step swap: **Selvi** (Tamil, `Winding 1` → `Ring Frame 1`) + **Manoj** (Hindi, free → `Winding 1`).
5. Supervisor approves the swap plan → both accept → hard rules pass → roster **auto-confirms** and writes the audit log.

---

## Architecture

```mermaid
flowchart TD
    W["Worker Mobile Browser (360px)"] -->|"Voice report / In-app yes-no / Cover link"| API["FastAPI Backend (Single Deployment)"]
    S["Supervisor Browser (PIN Login)"] -->|"Board / Plan Approval / Setup / Audit"| API
    API --> SPA["React + TypeScript + Tailwind (frontend/dist)"]
    API --> DB["SQLite + SQLAlchemy"]
    API --> SCHED["scheduler.py (Pure Python Hard Rules)"]
    API --> STT["Sarvam saaras:v4 (STT)"]
    API --> LLM["Sarvam sarvam-105b (Pydantic JSON Extraction)"]
    API --> TR["Sarvam sarvam-translate:v1 (Supervisor Translation)"]
    API --> TTS["Sarvam bulbul:v4-flash (TTS Read-Back & Prompts)"]
    API -.->|"Optional (TEST_CALL_NUMBER only)"| VA["Sarvam Voice Agents (Samvaad Outbound Calls)"]
    VA -.->|"Webhook (yes / no / unclear)"| API
```

---

## Which Sarvam Product Does What (and Where in the Code)

All Sarvam REST APIs were verified against `https://docs.sarvam.ai/llms.txt`, `.md` reference pages, and the OpenAPI specs.

| Sarvam Product | Model / Endpoint | Purpose in Shift Fixer | Code Location |
| --- | --- | --- | --- |
| **Saaras** (STT) | `saaras:v4` · `POST /speech-to-text` | Transcribes up to 30s worker absence clips and short in-app yes/no answers; auto-detects language | [sarvam.py](backend/app/sarvam.py) (`transcribe_audio`), [voice.py](backend/app/routers/voice.py) |
| **Sarvam 105B** (LLM) | `sarvam-105b` · `POST /v2/chat/completions` | Extracts `{intent, date_iso, shift_id, reason}` and classifies in-app yes/no replies; strictly validated with Pydantic (`VoiceExtraction`) | [sarvam.py](backend/app/sarvam.py) (`extract_absence_intent`), [voice.py](backend/app/routers/voice.py) (`_classify_yes_no_strict`) |
| **Sarvam Translate** | `sarvam-translate:v1` · `POST /translate` (`mode: "formal"`) | Translates the worker's original transcript into the supervisor's UI language and caches per language | [sarvam.py](backend/app/sarvam.py) (`translate_text`), [voice.py](backend/app/routers/voice.py) (`supervisor_translate_transcript`) |
| **Bulbul** (TTS) | `bulbul:v4-flash` · `POST /text-to-speech` (`mp3`) | Speaks absence read-back confirmation, in-app yes/no repeat-back, and cover prompts using verified persona IDs | [sarvam.py](backend/app/sarvam.py) (`synthesize_speech`), [languages.json](locales/languages.json) |
| **Voice Agents (Samvaad)** *(optional)* | Outbounds API (`X-API-Key`) + webhook | Outbound cover calls restricted to `TEST_CALL_NUMBER` from env; prompt saved in [voice_agent_prompt.md](docs/voice_agent_prompt.md) | [voice_agent.py](backend/app/voice_agent.py), [routers/voice_agent.py](backend/app/routers/voice_agent.py) |

Verified `bulbul:v4-flash` speakers in [languages.json](locales/languages.json):
- English (`en-IN`): `aparna_en_companion`
- Tamil (`ta-IN`): `nila_ta_customer`
- Hindi (`hi-IN`): `aparna_hi_customer`

---

## Supported Languages & Extensibility

- **Supported today:** Tamil (`ta`), Hindi (`hi`), and English (`en`), including code-mixed speech (Tanglish/Hinglish).
- **Fonts:** `Noto Sans`, `Noto Sans Tamil`, and `Noto Sans Devanagari`.
- **Language-neutral storage:** Machines, shifts, statuses, and rejection reasons are stored as IDs and translated only for display.
- **Adding a new language:** Add one entry to [languages.json](locales/languages.json) and one matching translation JSON file under `locales/`. No scheduler or frontend code changes required.
- Every worker screen, WhatsApp template, and TTS prompt uses that worker's preferred language; the supervisor can switch their own UI language at any time.

---

## Scheduling Hard Rules (Pure Python)

Enforced in [scheduler.py](backend/app/scheduler.py) across `Asia/Kolkata` timestamps, including midnight-crossing night shifts:
1. Worker must be active and skilled on the target machine.
2. Not absent and not already on an overlapping shift.
3. Meets minimum rest before and after (`min_rest_hours`, default `12h`).
4. Stays within max hours across **every rolling 7-day window** containing the shift (`max_weekly_hours`, default `48h`).
5. No machine may be left understaffed after the full plan is applied.
6. Never asks a worker who already declined this absence.

Search order: **direct cover** → **one-step swap** → **no valid cover** (with per-worker rejection reasons). Ranked by fewest people disturbed, then fewest rolling 7-day hours, then name.

---

## Local Setup & Tests

### Prerequisites
- Python 3.10+
- Node.js 18+

### Install & Run
```bash
# 1. Configure environment (never commit .env)
cp .env.example .env
# Edit .env to set SUPERVISOR_PIN, SESSION_SECRET, and SARVAM_API_KEY

# 2. Install backend dependencies
pip install -r backend/requirements.txt

# 3. Build frontend bundle (served by FastAPI)
npm --prefix frontend ci
npm --prefix frontend run build

# 4. Run single-server app
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/login` and enter the `SUPERVISOR_PIN` from your `.env`. Worker links have no login and are generated inside **Workers** and **Absence Detail**.

### Run Tests
```bash
python -m pytest backend/tests -v
```
Current suite: **35 tests** covering every hard rule, midnight-crossing shifts, rolling 7-day windows across Monday boundaries, 1-step swaps, no valid cover, decline/timeout → `needs_decision`, accepted-partner cancellation notices, competing absences during auto-confirm, duplicate-tap idempotency, expiring/revocable links, PIN rate limiting, Render startup guards/auto-reseeding, mocked Tamil/Hindi/English Sarvam pipelines, invalid LLM output, `TEST_CALL_NUMBER` enforcement, and webhook secret log redaction.

### Deploy on Render (Free Tier)
1. Push the repository to GitHub.
2. In Render, create a **New Blueprint** pointing at [render.yaml](render.yaml).
3. Set the required environment variables in the Render dashboard (never commit secrets):
   - `APP_ENV=production`
   - `SUPERVISOR_PIN` (non-default, at least 4 characters)
   - `SESSION_SECRET` (auto-generated by Render; 16+ characters)
   - `SARVAM_API_KEY` (enables voice recording, TTS, in-app voice yes/no, and transcript translation)
   - `PUBLIC_BASE_URL` (optional on Render; falls back to `RENDER_EXTERNAL_URL` — production startup fails if not `https://`)
4. Optional for dedicated outbound calling: add the `SARVAM_VA_*` variables listed in [.env.example](.env.example) plus `TEST_CALL_NUMBER` (calling stays disabled unless `TEST_CALL_NUMBER` is set).

---

## Honest Limits & Verification Status

- **Real outbound phone calls are NOT live-tested.** The Sarvam Voice Agents (Samvaad) integration (`backend/app/voice_agent.py` and webhook) has only been verified with **mocked OpenAPI contract tests**. Placing real PSTN calls requires configuring a Samvaad agent ([voice_agent_prompt.md](docs/voice_agent_prompt.md)), telephony number, `SARVAM_VA_*` env vars, and `TEST_CALL_NUMBER`.
- **Live Sarvam API test scope:** Verified live round-trips in Tamil, Hindi, and English using `bulbul:v4-flash` → `saaras:v4` → `sarvam-105b` → `sarvam-translate:v1` with synthesized MP3 audio. Real phone `MediaRecorder` codecs (Android Chrome `audio/webm` / iOS Safari `audio/mp4`) and human code-mixed speech (Tanglish/Hinglish) have not yet been live-tested end to end.
- **No Samvaad call audio storage:** Shift Fixer saves and plays back workers' **absence report** voice clips, not PSTN call recordings from Samvaad (only call status, validated `yes`/`no`/`unclear` answer, and sanitized webhook metadata are stored).
- **Render free-tier storage is ephemeral:** SQLite data and uploaded audio files reset whenever the container restarts or redeploys. On startup, the app seeds empty databases and auto-reseeds if the seeded demo date is in the past.
- **No WhatsApp Business API or SMS:** "Share on WhatsApp" opens a prefilled `wa.me` link and the supervisor presses send.
- **No native mobile app:** Shift Fixer is a mobile-first web app designed for 360px phone browsers over HTTPS. The 360px layout has been reviewed in code/CSS, not yet screenshot-audited on physical devices.
- **Demo limits & synthetic data:** Default limits (`12h` rest, `48h` rolling 7-day max, `30 min` timeout, `7-day` portal link expiry) are configurable demo values, not legal advice. All seeded people and phone numbers are fictional.
