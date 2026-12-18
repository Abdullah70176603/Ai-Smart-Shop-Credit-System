# Al-Jannat Store — Smart AI Khata & WhatsApp Ledger

AI-powered credit (udhaar), payment (jama), and WhatsApp receipt ledger for **Al-Jannat Store** built with HTML/CSS/JavaScript, Python FastAPI, SQLite, and OpenAI (`gpt-4o-mini` + `whisper-1`).

## Project Structure

```
al-jannat-store/
├── frontend/
│   ├── index.html          # Dashboard HTML shell (6 workspace tabs)
│   ├── style.css           # Tangerine Orange & Crisp White theme styles
│   └── app.js              # Live voice typing, API calls, charts & chatbot logic
├── backend/
│   ├── main.py             # FastAPI app, SQLite operations, OpenAI, WhatsApp & Email
│   ├── whatsapp_web.py     # Microsoft Edge CDP WhatsApp Web automation
│   ├── .env                # Secret credentials (ignored by git)
│   ├── .env.example        # Environment variable template
│   ├── requirements.txt    # Python dependencies
│   └── al_jannat_khata.db  # SQLite database
├── .gitignore
├── README.md
└── start.bat               # One-click Windows launcher
```

## Setup & Run

1. Copy `backend/.env.example` to `backend/.env` and fill in your credentials (`OPENAI_API_KEY`, optional Meta WhatsApp Cloud API tokens, and optional Gmail SMTP details).
2. Double-click `start.bat` (or run from terminal):
   - Starts the FastAPI server at `http://127.0.0.1:8000`
   - Opens the dashboard automatically in your default browser.

## Key Features

- **Real-Time Live Voice Typing + Whisper AI:** Speak in Urdu, Roman Urdu, or English to transcribe live into the command bar and parse single or multi-customer entries.
- **Cumulative Khata Tracking:** Automatically tracks previous balance + new items = updated total, plus partial payments (`jama`) and full khata clearance (`khata clear kar do`).
- **3-Layer WhatsApp Integration:** Meta WhatsApp Cloud API (`backend/.env`), Edge CDP WhatsApp Web automation, and 1-click `wa.me` fallback.
- **Soft Due-Date Reminders:** Automated reminders with owner EasyPaisa / JazzCash details.
- **Product & Khata AI Chatbot:** Scoped OpenAI assistant that answers store questions and executes ledger actions via tool calls.
