# Al-Jannat Store — Smart AI Khata & WhatsApp Ledger

AI-powered credit (`udhaar`), payment (`jama`), credit limit management, and WhatsApp receipt ledger for **Al-Jannat Store** built with HTML/CSS/JavaScript, Python FastAPI, SQLite, and OpenAI (`gpt-4o-mini` + `whisper-1`).

## Project Structure

```
al-jannat-store/
├── frontend/
│   ├── index.html          # Dashboard HTML shell (6 workspace tabs)
│   ├── style.css           # Tangerine Orange & Crisp White theme styles
│   └── app.js              # Live voice typing, API calls, charts & chatbot logic
├── backend/
│   ├── main.py             # FastAPI app, SQLite operations, OpenAI, WhatsApp & Email
│   ├── whatsapp_web.py     # Local Windows Edge CDP WhatsApp Web automation
│   ├── .env                # Local secret credentials (ignored by git)
│   ├── .env.example        # Environment variable template
│   ├── requirements.txt    # Python dependencies
│   └── al_jannat_khata.db  # SQLite database
├── render.yaml             # Render Blueprint configuration
├── requirements.txt        # Delegates to backend/requirements.txt for Render
├── .gitignore
├── README.md
└── start.bat               # One-click Windows local launcher
```

## Local Setup & Run (Windows)

1. Copy `backend/.env.example` to `backend/.env` and add your `OPENAI_API_KEY`.
2. Double-click `start.bat` (opens `http://127.0.0.1:8000` and launches FastAPI).
3. On local Windows, click **Connect WhatsApp** and scan the QR code in Edge for background auto-sending.

## Deploy on Render

1. Push this repository to GitHub.
2. In **Render Dashboard**, click **New +** -> **Web Service** (or **Blueprint** to auto-read `render.yaml`) and connect your GitHub repository.
3. Verify the service settings:
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r backend/requirements.txt`
   - **Start Command:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
   - **Health Check Path:** `/api/health`
4. Add Environment Variables in Render:
   - Required for AI voice & chatbot: `OPENAI_API_KEY` (and `OPENAI_MODEL=gpt-4o-mini`)
   - Optional for Cloud WhatsApp auto-send: `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID`, `META_GRAPH_API_VERSION=v20.0` (if omitted, 1-click `wa.me` WhatsApp links remain active)
   - Optional for Email alerts: `OWNER_EMAIL`, `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER`, `SMTP_PASS`
   - Optional persistent SQLite storage (if attaching a Render Disk at `/var/data`): `DB_PATH=/var/data/al_jannat_khata.db`
5. Click **Deploy Web Service**. Render provides HTTPS automatically so microphone voice input works in desktop and mobile browsers.
