from __future__ import annotations

import base64
import calendar
import io
import json
import os
import re
import smtplib
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Literal, Optional

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from openai import OpenAI
from pydantic import BaseModel

from backend.whatsapp_web import ensure_whatsapp_web_ready, get_whatsapp_contact_names, get_whatsapp_web_status, launch_whatsapp_web, send_via_whatsapp_web

BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend"
ENV_PATH = BACKEND_DIR / ".env"
load_dotenv(ENV_PATH)

_custom_db = os.getenv("DB_PATH", "").strip()
DB_PATH = Path(_custom_db) if _custom_db else (BACKEND_DIR / "al_jannat_khata.db")
INDEX_HTML = FRONTEND_DIR / "index.html"
IS_CLOUD = os.name != "nt" and bool(os.getenv("RENDER") or os.getenv("PORT"))

DEFAULT_PAYMENT_OWNER = "Muhammad Abdullah"
DEFAULT_PAYMENT_NUMBER = "03234209185"

app = FastAPI(title="Al-Jannat Store — Smart AI Khata API", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def get_env_setting(name: str, default: str = "") -> str:
    val = os.getenv(name, "").strip()
    if not val and ENV_PATH.exists():
        val = (dotenv_values(ENV_PATH).get(name) or "").strip()
    return val or default


def get_openai_api_key() -> str:
    """Read OPENAI_API_KEY from environment or .env without hardcoding secrets."""
    key = get_env_setting("OPENAI_API_KEY")
    if key in {"", "your_openai_api_key_here"}:
        return ""
    return key


def get_openai_client() -> Optional[OpenAI]:
    api_key = get_openai_api_key()
    return OpenAI(api_key=api_key) if api_key else None


def get_openai_model() -> str:
    return get_env_setting("OPENAI_MODEL", "gpt-4o-mini")


def normalize_pk_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return ""
    if digits.startswith("0") and len(digits) >= 10:
        return "92" + digits[1:]
    if digits.startswith("3") and len(digits) == 10:
        return "92" + digits
    return digits


def build_wa_url(phone: str, message: str) -> str:
    norm = normalize_pk_phone(phone)
    encoded = urllib.parse.quote(message)
    return f"https://wa.me/{norm}?text={encoded}" if norm else f"https://wa.me/?text={encoded}"


def build_mailto_url(to_email: str, subject: str, body: str) -> str:
    params = urllib.parse.urlencode({"subject": subject, "body": body})
    return f"mailto:{urllib.parse.quote(to_email)}?{params}"


def build_whatsapp_message(
    name: str,
    tx_type: str,
    amount: int,
    items: list[str],
    prev_balance: int,
    new_balance: int,
    limit: int,
    tx_date: str,
    tx_time: str,
    prior_entries: Optional[list[dict]] = None,
) -> str:
    label = "Jama (Wapasi)" if tx_type == "payment" else "Naqad Cash" if tx_type == "cash_out" else "Udhaar Saaman"
    sign = "-" if tx_type == "payment" else "+"
    lines = [
        "*Al-Jannat Store — Khata Update*",
        f"Assalam-o-Alaikum {name},",
        f"Date & Time: {tx_date} {tx_time}",
        "",
        f"Pichla Baqaya (Previous): Rs. {prev_balance:,}",
    ]
    if prior_entries:
        for pe in prior_entries[:3]:
            p_sign = "-" if pe["tx_type"] == "payment" else "+"
            lines.append(f"  • Pehle ({pe['tx_date']}): {p_sign}Rs. {pe['amount']:,} ({', '.join(pe['items'])})")
    lines.extend(
        [
            f"Aaj Ki Entry ({label}): {sign}Rs. {amount:,}",
            f"Tafseel: {', '.join(items)}",
            "-------------------",
            f"*Kul Total Baqaya: Rs. {new_balance:,}*",
        ]
    )
    if limit > 0 and new_balance > limit:
        lines.append(
            f"Alert: Aapki credit limit (Rs. {limit:,}) cross ho chuki hai. Barah-e-karam baqaya jama karwa dein."
        )
    lines.append("Shukriya! — Al-Jannat Store")
    return "\n".join(lines)


def build_soft_reminder_message(
    name: str,
    balance: int,
    due_day: int,
    payment_owner: str,
    easypaisa: str,
    jazzcash: str,
) -> str:
    now_str = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    due_label = "Month End" if due_day >= 28 else f"Har Mahine ki {due_day} Tareekh"
    return "\n".join(
        [
            "*Al-Jannat Store — Soft Payment Reminder*",
            f"Assalam-o-Alaikum {name},",
            f"Date & Time: {now_str}",
            f"Umeed hai aap khairiyat se honge. Aapke khate ka mahana hisab ({due_label}) complete ho gaya hai.",
            f"*Kul Baqaya Raqam: Rs. {balance:,}*",
            "",
            "Aap apni sahulat se neeche diye gaye account par payment send kar sakte hain:",
            f"• Account Name: {payment_owner}",
            f"• EasyPaisa: {easypaisa}",
            f"• JazzCash: {jazzcash}",
            "",
            "Payment bhej kar screenshot share kar dein. Shukriya! — Al-Jannat Store",
        ]
    )


def send_whatsapp_cloud_if_configured(phone: str, message: str) -> str:
    token = get_env_setting("WHATSAPP_TOKEN")
    phone_id = get_env_setting("WHATSAPP_PHONE_ID")
    graph_version = get_env_setting("META_GRAPH_API_VERSION", "v20.0")
    norm = normalize_pk_phone(phone)
    if not token or not phone_id or not norm:
        return "ready_wa_link"

    url = f"https://graph.facebook.com/{graph_version}/{phone_id}/messages"
    payload = json.dumps(
        {"messaging_product": "whatsapp", "to": norm, "type": "text", "text": {"body": message}}
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            if 200 <= resp.status < 300:
                return "sent_cloud"
    except Exception:
        pass
    return "ready_wa_link"


def send_email_if_configured(subject: str, body: str) -> tuple[str, str]:
    owner_email = get_env_setting("OWNER_EMAIL")
    smtp_host = get_env_setting("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(get_env_setting("SMTP_PORT", "587") or 587)
    smtp_user = get_env_setting("SMTP_USER")
    smtp_pass = get_env_setting("SMTP_PASS")

    if not owner_email or not smtp_user or not smtp_pass or owner_email == "your_email@gmail.com":
        return owner_email, "ready_mailto"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = owner_email
    msg.set_content(body)
    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return owner_email, "sent_smtp"
    except Exception:
        return owner_email, "smtp_failed_mailto_ready"


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def get_payment_settings(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT owner_name, easypaisa_number, jazzcash_number FROM store_settings WHERE id = 1").fetchone()
    if not row:
        return {
            "ownerName": DEFAULT_PAYMENT_OWNER,
            "easypaisa": DEFAULT_PAYMENT_NUMBER,
            "jazzcash": DEFAULT_PAYMENT_NUMBER,
        }
    return {
        "ownerName": row["owner_name"],
        "easypaisa": row["easypaisa_number"],
        "jazzcash": row["jazzcash_number"],
    }


def seed_db(conn: sqlite3.Connection) -> None:
    today = date.today()
    yest = (today - timedelta(days=1)).isoformat()
    prev = (today - timedelta(days=4)).isoformat()
    today_s = today.isoformat()

    customers = [
        ("c_kashif", "Kashif", "0300-1122334", 30000, 1, ""),
        ("c_usman", "Usman", "0321-4455667", 15000, 1, ""),
        ("c_bilal", "Bilal", "0333-7788990", 10000, 1, ""),
        ("c_talha", "Talha", "0345-9900112", 5000, 1, ""),
    ]
    conn.executemany(
        "INSERT INTO customers (id, name, phone, credit_limit, due_day, last_reminded_month) VALUES (?, ?, ?, ?, ?, ?)",
        customers,
    )

    txs = [
        ("tx_1", "c_kashif", "udhaar", 18500, json.dumps(["50kg Atta Bag", "10L Cooking Oil", "5kg Daal Chana"]), "Monthly Rashan", prev, "10:15 AM", 0, 18500, 1),
        ("tx_2", "c_kashif", "cash_out", 10000, json.dumps(["Naqad Cash"]), "Urgent cash taken", yest, "03:40 PM", 18500, 28500, 2),
        ("tx_3", "c_usman", "udhaar", 12400, json.dumps(["1 Carton Tea", "5kg Sugar", "6x Soap Pack"]), "Hotel supplies", yest, "05:10 PM", 0, 12400, 3),
        ("tx_4", "c_bilal", "udhaar", 6200, json.dumps(["2kg Ghee", "3kg Basmati Rice", "2x Cold Drink"]), "Home groceries", prev, "11:20 AM", 0, 6200, 4),
        ("tx_5", "c_bilal", "payment", 2000, json.dumps(["Udhaar Jama (Cash Received)"]), "Partial payment", today_s, "01:05 PM", 6200, 4200, 5),
        ("tx_6", "c_talha", "udhaar", 120, json.dumps(["1 kilo Cheeni", "1 kilo Surf"]), "AI logged entry", today_s, "02:30 PM", 0, 120, 6),
    ]
    conn.executemany(
        "INSERT INTO transactions (id, customer_id, tx_type, amount, items_json, note, tx_date, tx_time, prev_balance, new_balance, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        txs,
    )

    talha_msg = build_whatsapp_message("Talha", "udhaar", 120, ["1 kilo Cheeni", "1 kilo Surf"], 0, 120, 5000, today_s, "02:30 PM")
    conn.execute(
        "INSERT INTO whatsapp_logs (id, customer_id, customer_name, phone, message, wa_url, status, log_kind, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "wa_seed_1",
            "c_talha",
            "Talha",
            "0345-9900112",
            talha_msg,
            build_wa_url("0345-9900112", talha_msg),
            "ready_wa_link",
            "entry",
            datetime.now().strftime("%Y-%m-%d %I:%M %p"),
        ),
    )
    conn.execute(
        "INSERT INTO email_logs (id, recipient, subject, body, mailto_url, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "em_seed_1",
            "",
            "Al-Jannat Store: Talha +Rs. 120",
            talha_msg,
            build_mailto_url("", "Al-Jannat Store: Talha +Rs. 120", talha_msg),
            "ready_mailto",
            datetime.now().strftime("%Y-%m-%d %I:%M %p"),
        ),
    )


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS customers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL DEFAULT '',
                credit_limit INTEGER NOT NULL DEFAULT 10000,
                due_day INTEGER NOT NULL DEFAULT 1,
                last_reminded_month TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                tx_type TEXT NOT NULL CHECK(tx_type IN ('udhaar', 'cash_out', 'payment')),
                amount INTEGER NOT NULL,
                items_json TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                tx_date TEXT NOT NULL,
                tx_time TEXT NOT NULL DEFAULT '',
                prev_balance INTEGER NOT NULL DEFAULT 0,
                new_balance INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS whatsapp_logs (
                id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                message TEXT NOT NULL,
                wa_url TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ready_wa_link',
                log_kind TEXT NOT NULL DEFAULT 'entry',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_logs (
                id TEXT PRIMARY KEY,
                recipient TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                mailto_url TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ready_mailto',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS store_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                owner_name TEXT NOT NULL,
                easypaisa_number TEXT NOT NULL,
                jazzcash_number TEXT NOT NULL
            )
            """
        )
        ensure_column(conn, "customers", "due_day", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(conn, "customers", "last_reminded_month", "TEXT NOT NULL DEFAULT ''")
        ensure_column(conn, "transactions", "tx_time", "TEXT NOT NULL DEFAULT ''")
        ensure_column(conn, "transactions", "prev_balance", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(conn, "transactions", "new_balance", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(conn, "whatsapp_logs", "log_kind", "TEXT NOT NULL DEFAULT 'entry'")

        if conn.execute("SELECT COUNT(*) FROM store_settings").fetchone()[0] == 0:
            conn.execute(
                "INSERT INTO store_settings (id, owner_name, easypaisa_number, jazzcash_number) VALUES (1, ?, ?, ?)",
                (DEFAULT_PAYMENT_OWNER, DEFAULT_PAYMENT_NUMBER, DEFAULT_PAYMENT_NUMBER),
            )
        if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
            seed_db(conn)


def queue_due_reminders_if_needed(
    conn: sqlite3.Connection, force_all: bool = False, target_customer_id: Optional[str] = None
) -> list[dict]:
    today = date.today()
    ym = today.isoformat()[:7]
    last_day_of_month = calendar.monthrange(today.year, today.month)[1]
    is_month_end = today.day == last_day_of_month
    settings = get_payment_settings(conn)

    query = "SELECT id, name, phone, credit_limit, due_day, last_reminded_month FROM customers"
    params: tuple = ()
    if target_customer_id:
        query += " WHERE id = ?"
        params = (target_customer_id,)
    cust_rows = conn.execute(query, params).fetchall()

    created_reminders: list[dict] = []
    for c in cust_rows:
        bal_row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN tx_type = 'payment' THEN -amount ELSE amount END), 0) AS bal FROM transactions WHERE customer_id = ?",
            (c["id"],),
        ).fetchone()
        balance = int(bal_row["bal"])
        if balance <= 0:
            continue

        due_day = int(c["due_day"] or 1)
        is_due_today = (today.day == due_day) or (due_day >= 28 and is_month_end)
        already_reminded = c["last_reminded_month"] == ym

        if not force_all and not target_customer_id and (not is_due_today or already_reminded):
            continue

        msg = build_soft_reminder_message(
            c["name"],
            balance,
            due_day,
            settings["ownerName"],
            settings["easypaisa"],
            settings["jazzcash"],
        )
        wa_url = build_wa_url(c["phone"], msg)
        wa_status = send_whatsapp_cloud_if_configured(c["phone"], msg)
        if wa_status != "sent_cloud" and force_all:
            web_status = get_whatsapp_web_status()
            if web_status.get("loggedIn"):
                wa_status, _ = send_via_whatsapp_web(c["name"], c["phone"], msg)
        now_ms = int(time.time() * 1000) + len(created_reminders)
        wa_id = f"wa_rem_{now_ms}"
        now_str = datetime.now().strftime("%Y-%m-%d %I:%M %p")

        conn.execute(
            "INSERT INTO whatsapp_logs (id, customer_id, customer_name, phone, message, wa_url, status, log_kind, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'reminder', ?)",
            (wa_id, c["id"], c["name"], c["phone"], msg, wa_url, wa_status, now_str),
        )
        conn.execute("UPDATE customers SET last_reminded_month = ? WHERE id = ?", (ym, c["id"]))

        subject = f"Payment Reminder: {c['name']} (Rs. {balance:,}) — Al-Jannat Store"
        recipient, email_status = send_email_if_configured(subject, msg)
        conn.execute(
            "INSERT INTO email_logs (id, recipient, subject, body, mailto_url, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"em_rem_{now_ms}", recipient, subject, msg, build_mailto_url(recipient, subject, msg), email_status, now_str),
        )

        created_reminders.append(
            {
                "id": wa_id,
                "customerId": c["id"],
                "customerName": c["name"],
                "phone": c["phone"],
                "balance": balance,
                "message": msg,
                "waUrl": wa_url,
                "status": wa_status,
            }
        )
    return created_reminders


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    with get_conn() as conn:
        queue_due_reminders_if_needed(conn, force_all=False)


class AIEntryRequest(BaseModel):
    text: str


class VoiceEntryRequest(BaseModel):
    audioBase64: str
    mimeType: str = "audio/webm"


class CustomerCreateRequest(BaseModel):
    name: str
    phone: str = ""
    limit: int = 10000
    dueDay: int = 1


class CustomerUpdateRequest(BaseModel):
    limit: Optional[int] = None
    phone: Optional[str] = None
    dueDay: Optional[int] = None


class PaymentSettingsRequest(BaseModel):
    ownerName: str
    easypaisa: str
    jazzcash: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    message: str
    history: list[ChatMessage] = []


def parse_entries_with_openai(text: str, known_names: list[str], wa_contacts: Optional[list[str]] = None) -> Optional[list[dict]]:
    """Use official OpenAI SDK to extract ONE or MULTIPLE khata entries from Roman Urdu/Urdu/English text."""
    client = get_openai_client()
    if not client:
        return None

    system_msg = (
        "You are an AI Khata parser for Al-Jannat Store (a Pakistani shop). "
        "The shopkeeper may speak or type ONE or MULTIPLE customer commands in Urdu, Roman Urdu, or English. "
        "Return strict JSON: {\"entries\": [{\"customer_name\": string, \"tx_type\": \"udhaar\"|\"cash_out\"|\"payment\"|\"credit_limit\", "
        "\"amount\": non-negative integer PKR, \"settle_full\": boolean, \"items\": [non-empty strings]}]}. "
        "CRITICAL PAKISTANI SHOP RULES FOR tx_type: "
        "- CREDIT LIMIT UPDATE: If the shopkeeper says to set/change/update a customer's credit limit (e.g. 'Usman ki limit 20000 kar do', 'Bilal ki credit limit 15 hazar rakh do', 'Shahmeer ki limit barha kar 50000 kar do'), set tx_type='credit_limit', amount=<limit in integer PKR>, items=['Credit Limit Updated']. "
        "- ADDING UDHAAR (DEBT): 'ke khate mein daal do', 'ke khate mein add kar lo', 'ke khate mein likh do', 'ke khate 1000', 'saman le gaya', 'udhaar' ALL MEAN ADDING DEBT -> tx_type MUST BE 'udhaar'! "
        "- PAYMENT RECEIVED (SUBTRACT DEBT): Use tx_type='payment' whenever the customer paid/returned money or shopkeeper received payment (e.g. 'wasool ho gaya', 'wusool ho gaye', 'وصول ہو گئے', 'mile hain', 'minus kar do', 'jama karwaye', 'wapas kiye', 'udhaar utara', 'payment di', 'paid', 'khata clear', 'khata khatam', 'hisab poora'). "
        "- If the user says to clear/settle/finish the ENTIRE khata WITHOUT an amount to add (e.g. 'Shahmeer ka khata clear kar do', 'Talha ke paise khatam kar do', 'Bilal ka hisab poora ho gaya'), set tx_type='payment', settle_full=true, amount=0. NEVER set settle_full=true if the user specifies adding an amount like '5000 daal do' (even if speech misheard 'khata' as 'khatam'). "
        "- Use 'cash_out' only when customer took naqad cash. "
        "Convert Urdu number words ('20 hazar', 'do hazar', '500') accurately into integer PKR. "
        "STRICT CUSTOMER IDENTITY & NO-MIXUP RULES: "
        "1. Always return customer_name in clean Roman/English matching the exact person spoken (or matching WhatsApp contacts when clearly the same person: e.g. 'کوئی معافی نہیں'->'Koi Mafiii Niii', 'جٹ جی'/'Jat ji'->'Jatt G', 'حافظ عقیب'/'Hafiz Aaqib'->'Hafiz Aqib', 'عقیب'/'عاقب'/'آقب'->'Aaqib', 'شاہمیر'->'Shahmeer', 'مبین'->'Mubeen', 'موئیز'->'Moiz'). "
        "2. NEVER merge distinct people (keep 'Hafiz Aqib' separate from 'Aaqib', keep 'Mubeen Yol' separate from 'Mubeen'). "
        "3. NEVER substitute an existing customer name like 'Aaqib' or 'Shahmeer' when the speaker named a DIFFERENT person or nickname!"
    )
    user_msg = f"Known DB customers: {known_names}\nWhatsApp contacts: {wa_contacts or []}\nInput: {text}"
    try:
        resp = client.chat.completions.create(
            model=get_openai_model(),
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}],
            temperature=0,
            timeout=15,
        )
        data = json.loads(resp.choices[0].message.content or "{}")
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, list):
            if data.get("customer_name") and (data.get("amount") or data.get("settle_full")):
                raw_entries = [data]
            else:
                return None

        cleaned: list[dict] = []
        for item in raw_entries:
            settle_full = bool(item.get("settle_full"))
            amount = int(item.get("amount") or 0)
            name = str(item.get("customer_name", "")).strip()
            tx_type = item.get("tx_type", "udhaar")
            items_list = item.get("items") or (["Full Khata Cleared (Paise Jama)"] if settle_full else ["General Store Items"])
            if name and tx_type in {"udhaar", "cash_out", "payment", "credit_limit"} and (amount > 0 or (tx_type == "payment" and settle_full)):
                cleaned.append(
                    {
                        "customer_name": name,
                        "tx_type": tx_type,
                        "amount": amount,
                        "settle_full": settle_full,
                        "items": [str(i).strip() for i in items_list if str(i).strip()] or ["General Store Items"],
                    }
                )
        return cleaned or None
    except Exception:
        return None


def parse_single_fallback(segment: str, known_names: list[str]) -> Optional[dict]:
    clean = segment.strip()
    if not clean:
        return None
    lower = clean.lower()

    is_limit = bool(re.search(r"\b(limit|credit\s*limit|لمٹ|کریڈٹ)\b", lower))
    settle_full = (not is_limit) and bool(re.search(r"\b(clear|khatam|poora|pura|settle|settled|nil|zero|saara|sara|saare|sare)\b", lower)) and bool(
        re.search(r"\b(khata|khaata|hisab|hisaab|balance|udhaar|udhar|clear|settle|khatam|paise)\b", lower)
    )

    tx_type: Literal["udhaar", "cash_out", "payment", "credit_limit"] = "udhaar"
    if is_limit:
        tx_type = "credit_limit"
    elif settle_full or re.search(r"(jama|wapas|wapasi|paid|pay|deposit|utara|received|diye|diya|aa gaye|wasool|wusool|wasooli|minus|kat|mile|mila|mili|وصول)", lower):
        tx_type = "payment"
    elif re.search(r"\b(naqad|nagad|cash)\b", lower) and not re.search(r"items?|saaman|cheeni|surf|atta|sugar|khate|khata", lower):
        tx_type = "cash_out"

    amt_match = re.search(r"(?:rs\.?|rupay|rupaye|rupees|pkr)?\s*(\d[\d,]*)(?:\s*(k|hazar|ہزار)\b)?", clean, re.IGNORECASE)
    amount = int(amt_match.group(1).replace(",", "")) if amt_match else 0
    if amt_match and amt_match.group(2):
        amount *= 1000
    if amount <= 0 and not (tx_type == "payment" and settle_full):
        return None

    all_names = sorted(set(known_names), key=len, reverse=True)
    customer_name = ""
    for name in all_names:
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", clean, re.IGNORECASE):
            customer_name = name
            break
    if not customer_name:
        m = re.match(r"^(?:aur\s+|and\s+)?(.+?)(?:\s+(?:k[eia]\s+kh?at[ea]|ko|ne|rs\.?|limit|\d))", clean, re.IGNORECASE)
        if m:
            customer_name = m.group(1).strip().title()
        else:
            m2 = re.match(r"^(?:aur\s+|and\s+)?([A-Za-z\u0600-\u06FF\u0900-\u097F]+)\b", clean, re.IGNORECASE)
            if not m2:
                return None
            customer_name = m2.group(1).capitalize()

    items: list[str] = []
    if settle_full and amount <= 0:
        items = ["Full Khata Cleared (Paise Jama)"]
    elif ":" in clean:
        after_colon = clean.split(":", 1)[1].strip()
        items = [s.strip() for s in re.split(r",| aur | and |\+", after_colon, flags=re.IGNORECASE) if s.strip()]
    else:
        items = [
            m.strip()
            for m in re.findall(
                r"\b\d+\s*(?:kg|kilo|g|gram|litre|liter|l|pack|packet|piece|pcs|bottle|carton)\s+[a-zA-Z]+",
                clean,
                re.IGNORECASE,
            )
        ]

    if not items:
        items = (
            ["Credit Limit Updated"]
            if tx_type == "credit_limit"
            else ["Udhaar Jama (Cash Received)"]
            if tx_type == "payment"
            else ["Naqad Cash"]
            if tx_type == "cash_out"
            else ["General Store Items"]
        )

    return {"customer_name": customer_name, "tx_type": tx_type, "amount": amount, "settle_full": settle_full, "items": items}


def parse_entries_fallback(text: str, known_names: list[str]) -> list[dict]:
    # Split multi-person entries like "Shahmeer 180 rupay, Nimra 500 rupay aur Mubeen 600 rupay"
    if ":" not in text:
        parts = [p.strip() for p in re.split(r",|\s+aur\s+|\s+and\s+|\n+", text, flags=re.IGNORECASE) if p.strip()]
        if len(parts) > 1:
            parsed_parts = [parse_single_fallback(p, known_names) for p in parts]
            valid = [p for p in parsed_parts if p is not None]
            if len(valid) >= 2:
                return valid

    single = parse_single_fallback(text, known_names)
    if not single:
        raise HTTPException(status_code=400, detail="Customer aur amount samajh nahi aayi (e.g. 'Shahmeer 180, Nimra 500').")
    return [single]


def build_state(conn: sqlite3.Connection) -> dict:
    ym = date.today().isoformat()[:7]
    cust_rows = conn.execute(
        "SELECT id, name, phone, credit_limit, due_day, last_reminded_month FROM customers ORDER BY name"
    ).fetchall()
    tx_rows = conn.execute(
        "SELECT id, customer_id, tx_type, amount, items_json, note, tx_date, tx_time, prev_balance, new_balance FROM transactions ORDER BY created_at DESC, rowid DESC"
    ).fetchall()
    wa_rows = conn.execute(
        "SELECT id, customer_id, customer_name, phone, message, wa_url, status, log_kind, created_at FROM whatsapp_logs ORDER BY rowid DESC LIMIT 40"
    ).fetchall()
    em_rows = conn.execute(
        "SELECT id, recipient, subject, body, mailto_url, status, created_at FROM email_logs ORDER BY rowid DESC LIMIT 25"
    ).fetchall()

    return {
        "customers": [
            {
                "id": r["id"],
                "name": r["name"],
                "phone": r["phone"],
                "limit": r["credit_limit"],
                "dueDay": int(r["due_day"] or 1),
                "lastRemindedMonth": r["last_reminded_month"] or "",
            }
            for r in cust_rows
        ],
        "transactions": [
            {
                "id": r["id"],
                "customerId": r["customer_id"],
                "type": r["tx_type"],
                "amount": r["amount"],
                "items": json.loads(r["items_json"]),
                "note": r["note"],
                "date": r["tx_date"],
                "time": r["tx_time"] or "",
                "prevBalance": int(r["prev_balance"] or 0),
                "newBalance": int(r["new_balance"] or 0),
            }
            for r in tx_rows
        ],
        "whatsappLogs": [
            {
                "id": r["id"],
                "customerId": r["customer_id"],
                "customerName": r["customer_name"],
                "phone": r["phone"],
                "message": r["message"],
                "waUrl": r["wa_url"],
                "status": r["status"],
                "kind": r["log_kind"] or "entry",
                "createdAt": r["created_at"],
            }
            for r in wa_rows
        ],
        "emailLogs": [
            {
                "id": r["id"],
                "recipient": r["recipient"],
                "subject": r["subject"],
                "body": r["body"],
                "mailtoUrl": r["mailto_url"],
                "status": r["status"],
                "createdAt": r["created_at"],
            }
            for r in em_rows
        ],
        "paymentSettings": get_payment_settings(conn),
        "currentMonth": ym,
        "todayDay": date.today().day,
        "backend": "fastapi-sqlite",
        "isCloud": IS_CLOUD,
        "openaiConfigured": bool(get_openai_api_key()),
        "whatsappCloudConfigured": bool(get_env_setting("WHATSAPP_TOKEN") and get_env_setting("WHATSAPP_PHONE_ID")),
        "whatsappWeb": get_whatsapp_web_status(),
        "smtpConfigured": bool(get_env_setting("OWNER_EMAIL") and get_env_setting("SMTP_USER") and get_env_setting("SMTP_PASS")),
    }


def record_khata_entries(text: str) -> dict:
    wa_contacts = get_whatsapp_contact_names()
    with get_conn() as conn:
        known = [r["name"] for r in conn.execute("SELECT name FROM customers").fetchall()]
        openai_entries = parse_entries_with_openai(text, known, wa_contacts=wa_contacts)
        parser_used = "openai" if openai_entries else "local-rules"
        parsed_list = openai_entries or parse_entries_fallback(text, list(dict.fromkeys(known + wa_contacts)))

        now_dt = datetime.now()
        tx_date = now_dt.strftime("%Y-%m-%d")
        tx_time = now_dt.strftime("%I:%M %p")
        now_str = f"{tx_date} {tx_time}"
        base_ms = int(time.time() * 1000)

        results: list[dict] = []
        pending_dispatches: list[dict] = []
        for idx, parsed in enumerate(parsed_list):
            now_ms = base_ms + idx
            row = conn.execute(
                "SELECT id, name, phone, credit_limit FROM customers WHERE LOWER(name) = LOWER(?)",
                (parsed["customer_name"],),
            ).fetchone()

            is_new = False
            if not row:
                cid = f"c_{now_ms}"
                conn.execute(
                    "INSERT INTO customers (id, name, phone, credit_limit, due_day, last_reminded_month) VALUES (?, ?, '', 10000, 1, '')",
                    (cid, parsed["customer_name"]),
                )
                cust_id, cust_name, cust_phone, cust_limit = cid, parsed["customer_name"], "", 10000
                is_new = True
            else:
                cust_id, cust_name, cust_phone, cust_limit = row["id"], row["name"], row["phone"], row["credit_limit"]

            prev_row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN tx_type = 'payment' THEN -amount ELSE amount END), 0) AS bal FROM transactions WHERE customer_id = ?",
                (cust_id,),
            ).fetchone()
            prev_balance = int(prev_row["bal"])
            amt = int(parsed["amount"])

            if parsed["tx_type"] == "credit_limit":
                new_limit = max(0, amt)
                conn.execute("UPDATE customers SET credit_limit = ? WHERE id = ?", (new_limit, cust_id))
                results.append(
                    {
                        "action": "credit_limit_updated",
                        "customer": {"id": cust_id, "name": cust_name, "phone": cust_phone, "limit": new_limit},
                        "tx": {
                            "id": f"lim_{now_ms}",
                            "type": "credit_limit",
                            "amount": new_limit,
                            "items": [f"Credit Limit set to Rs. {new_limit:,}"],
                            "date": tx_date,
                            "time": tx_time,
                            "prevBalance": prev_balance,
                            "newBalance": prev_balance,
                        },
                        "prevBalance": prev_balance,
                        "newBalance": prev_balance,
                        "newLimit": new_limit,
                        "isNewCustomer": is_new,
                        "limitBreached": new_limit > 0 and prev_balance > new_limit,
                        "whatsapp": {"id": "", "phone": cust_phone, "message": "", "waUrl": "", "status": "skipped_limit_update", "detail": "Credit limit updated"},
                        "email": {"id": "", "recipient": "", "subject": "", "mailtoUrl": "", "status": "skipped"},
                    }
                )
                continue

            if parsed.get("settle_full") and parsed["tx_type"] == "payment" and amt <= 0:
                amt = max(0, prev_balance)
                if amt == 0:
                    raise HTTPException(status_code=400, detail=f"{cust_name} ka khata pehle se hi clear (Rs. 0) hai.")
            new_balance = max(0, prev_balance - amt) if parsed["tx_type"] == "payment" else prev_balance + amt

            tx_id = f"tx_{now_ms}"
            conn.execute(
                "INSERT INTO transactions (id, customer_id, tx_type, amount, items_json, note, tx_date, tx_time, prev_balance, new_balance, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tx_id,
                    cust_id,
                    parsed["tx_type"],
                    amt,
                    json.dumps(parsed["items"]),
                    text.strip(),
                    tx_date,
                    tx_time,
                    prev_balance,
                    new_balance,
                    now_ms,
                ),
            )

            prior_rows = conn.execute(
                "SELECT tx_type, amount, items_json, tx_date FROM transactions WHERE customer_id = ? AND id != ? ORDER BY created_at DESC, rowid DESC LIMIT 3",
                (cust_id, tx_id),
            ).fetchall()
            prior_entries = [
                {
                    "tx_type": pr["tx_type"],
                    "amount": int(pr["amount"]),
                    "items": json.loads(pr["items_json"]),
                    "tx_date": pr["tx_date"],
                }
                for pr in reversed(prior_rows)
            ]

            wa_msg = build_whatsapp_message(
                cust_name,
                parsed["tx_type"],
                amt,
                parsed["items"],
                prev_balance,
                new_balance,
                cust_limit,
                tx_date,
                tx_time,
                prior_entries=prior_entries,
            )
            wa_url = build_wa_url(cust_phone, wa_msg)
            wa_id = f"wa_{now_ms}"
            conn.execute(
                "INSERT INTO whatsapp_logs (id, customer_id, customer_name, phone, message, wa_url, status, log_kind, created_at) VALUES (?, ?, ?, ?, ?, ?, 'ready_wa_link', 'entry', ?)",
                (wa_id, cust_id, cust_name, cust_phone, wa_msg, wa_url, now_str),
            )

            limit_breached = cust_limit > 0 and new_balance > cust_limit
            sign = "-" if parsed["tx_type"] == "payment" else "+"
            subject = (
                f"[ALERT LIMIT] Al-Jannat Store: {cust_name} {sign}Rs. {amt:,} (Total: Rs. {new_balance:,})"
                if limit_breached
                else f"Al-Jannat Store: {cust_name} {sign}Rs. {amt:,} (Total: Rs. {new_balance:,})"
            )
            em_id = f"em_{now_ms}"
            conn.execute(
                "INSERT INTO email_logs (id, recipient, subject, body, mailto_url, status, created_at) VALUES (?, '', ?, ?, '', 'ready_mailto', ?)",
                (em_id, subject, wa_msg, now_str),
            )

            entry_obj = {
                "customer": {"id": cust_id, "name": cust_name, "phone": cust_phone, "limit": cust_limit},
                "tx": {
                    "id": tx_id,
                    "type": parsed["tx_type"],
                    "amount": amt,
                    "items": parsed["items"],
                    "date": tx_date,
                    "time": tx_time,
                    "prevBalance": prev_balance,
                    "newBalance": new_balance,
                },
                "prevBalance": prev_balance,
                "newBalance": new_balance,
                "isNewCustomer": is_new,
                "limitBreached": limit_breached,
                "whatsapp": {"id": wa_id, "phone": cust_phone, "message": wa_msg, "waUrl": wa_url, "status": "ready_wa_link", "detail": ""},
                "email": {"id": em_id, "recipient": "", "subject": subject, "mailtoUrl": "", "status": "ready_mailto"},
            }
            results.append(entry_obj)
            pending_dispatches.append({"wa_id": wa_id, "em_id": em_id, "cust_name": cust_name, "cust_phone": cust_phone, "wa_msg": wa_msg, "subject": subject, "entry": entry_obj})

    # Dispatch WhatsApp & Email outside SQLite transaction lock so concurrent requests never hit "database is locked"
    for item in pending_dispatches:
        wa_status = send_whatsapp_cloud_if_configured(item["cust_phone"], item["wa_msg"])
        wa_detail = ""
        if wa_status != "sent_cloud":
            web_status = ensure_whatsapp_web_ready(wait_seconds=12.0)
            if web_status.get("loggedIn"):
                wa_status, wa_detail = send_via_whatsapp_web(item["cust_name"], item["cust_phone"], item["wa_msg"])
            elif web_status.get("state") == "qr_pending":
                wa_status = "qr_pending"
                wa_detail = "Edge mein WhatsApp Web QR code scan karein — message auto-send ho jayega."
            else:
                wa_detail = "WhatsApp Web connect nahi hai."
        recipient, email_status = send_email_if_configured(item["subject"], item["wa_msg"])
        mailto_url = build_mailto_url(recipient, item["subject"], item["wa_msg"])

        with get_conn() as conn2:
            conn2.execute("UPDATE whatsapp_logs SET status = ? WHERE id = ?", (wa_status, item["wa_id"]))
            conn2.execute("UPDATE email_logs SET recipient = ?, mailto_url = ?, status = ? WHERE id = ?", (recipient, mailto_url, email_status, item["em_id"]))

        item["entry"]["whatsapp"]["status"] = wa_status
        item["entry"]["whatsapp"]["detail"] = wa_detail
        item["entry"]["email"]["recipient"] = recipient
        item["entry"]["email"]["mailtoUrl"] = mailto_url
        item["entry"]["email"]["status"] = email_status

    with get_conn() as conn_final:
        first = results[0]
        return {
            **first,
            "entries": results,
            "count": len(results),
            "parser": parser_used,
            "transcript": text.strip(),
            "state": build_state(conn_final),
        }


def build_store_context_summary(state: dict) -> dict:
    ym = state["currentMonth"]
    balances: dict[str, int] = {c["id"]: 0 for c in state["customers"]}
    monthly: dict[str, int] = {c["id"]: 0 for c in state["customers"]}
    for t in state["transactions"]:
        cid = t["customerId"]
        amt = t["amount"]
        if cid in balances:
            balances[cid] += -amt if t["type"] == "payment" else amt
            if str(t["date"]).startswith(ym) and t["type"] != "payment":
                monthly[cid] += amt

    customer_summaries = []
    for c in state["customers"]:
        bal = balances[c["id"]]
        lim = c["limit"]
        customer_summaries.append(
            {
                "id": c["id"],
                "name": c["name"],
                "phone": c["phone"],
                "balance": bal,
                "monthlyCredit": monthly[c["id"]],
                "creditLimit": lim,
                "dueDay": c.get("dueDay", 1),
                "limitExceeded": lim > 0 and bal > lim,
                "nearLimit": lim > 0 and bal >= lim * 0.85,
            }
        )
    customer_summaries.sort(key=lambda x: x["monthlyCredit"], reverse=True)

    cust_name_map = {c["id"]: c["name"] for c in state["customers"]}
    products_map: dict[str, dict] = {}
    for t in state["transactions"]:
        cname = cust_name_map.get(t["customerId"], "Unknown")
        if t["type"] == "udhaar":
            for item in t["items"]:
                key = str(item).strip()
                if not key:
                    continue
                entry = products_map.setdefault(key, {"product": key, "timesBought": 0, "buyers": []})
                entry["timesBought"] += 1
                if cname not in entry["buyers"]:
                    entry["buyers"].append(cname)

    recent_txs = [
        {
            "date": t["date"],
            "time": t.get("time", ""),
            "customer": cust_name_map.get(t["customerId"], "Unknown"),
            "type": t["type"],
            "amount": t["amount"],
            "prevBalance": t.get("prevBalance", 0),
            "newBalance": t.get("newBalance", 0),
            "items": t["items"],
        }
        for t in state["transactions"][:20]
    ]

    return {
        "storeName": "Al-Jannat Store",
        "owner": "Muhammad Abdullah",
        "paymentAccounts": state["paymentSettings"],
        "whatsappCloudConfigured": state.get("whatsappCloudConfigured", False),
        "currentMonth": ym,
        "totalReceivable": sum(max(0, c["balance"]) for c in customer_summaries),
        "productsSold": sorted(products_map.values(), key=lambda x: x["timesBought"], reverse=True)[:25],
        "customers": customer_summaries,
        "recentTransactions": recent_txs,
    }


def answer_shop_question_fallback(question: str, summary: dict) -> str:
    q = question.lower()
    customers = summary["customers"]
    if any(w in q for w in ["sabse", "zyada", "highest", "top", "month", "mahine"]):
        top = customers[0] if customers else None
        if top:
            return f"Is mahine sabse zyada khata {top['name']} ka hai: Rs. {top['monthlyCredit']:,} (Total Baqaya: Rs. {top['balance']:,})."
    if any(w in q for w in ["limit", "block", "cross", "alert", "warning"]):
        flagged = [c for c in customers if c["limitExceeded"] or c["nearLimit"]]
        if not flagged:
            return "Abhi koi bhi customer credit limit ke qareeb ya cross nahi hua."
        return "Credit limit alerts:\n" + "\n".join(
            f"- {c['name']}: Rs. {c['balance']:,} / Limit Rs. {c['creditLimit']:,} ({'BLOCKED' if c['limitExceeded'] else 'Near Limit'})"
            for c in flagged
        )
    for c in customers:
        if c["name"].lower() in q:
            return f"{c['name']} ka total baqaya Rs. {c['balance']:,} hai (Limit: Rs. {c['creditLimit']:,}, Phone: {c['phone'] or 'Not set'})."
    return f"Al-Jannat Store ka total baqaya Rs. {summary['totalReceivable']:,} hai ({len(customers)} accounts)."


@app.get("/")
def serve_home():
    if INDEX_HTML.exists():
        return FileResponse(INDEX_HTML)
    return {"status": "Al-Jannat Store API running", "docs": "/docs"}


@app.get("/style.css")
def serve_css():
    css_file = FRONTEND_DIR / "style.css"
    if not css_file.exists():
        raise HTTPException(status_code=404, detail="style.css not found.")
    return FileResponse(css_file, media_type="text/css")


@app.get("/app.js")
def serve_js():
    js_file = FRONTEND_DIR / "app.js"
    if not js_file.exists():
        raise HTTPException(status_code=404, detail="app.js not found.")
    return FileResponse(js_file, media_type="application/javascript")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "db": str(DB_PATH),
        "isCloud": IS_CLOUD,
        "openaiConfigured": bool(get_openai_api_key()),
        "openaiModel": get_openai_model(),
        "whatsappCloudConfigured": bool(get_env_setting("WHATSAPP_TOKEN") and get_env_setting("WHATSAPP_PHONE_ID")),
        "whatsappWeb": get_whatsapp_web_status(),
        "smtpConfigured": bool(get_env_setting("OWNER_EMAIL") and get_env_setting("SMTP_USER") and get_env_setting("SMTP_PASS")),
    }


@app.get("/api/state")
def get_state():
    with get_conn() as conn:
        queue_due_reminders_if_needed(conn, force_all=False)
        return build_state(conn)


@app.post("/api/chat")
def shop_chatbot(body: ChatRequest):
    user_message = body.message.strip()
    if not user_message:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    with get_conn() as conn:
        state = build_state(conn)
    summary = build_store_context_summary(state)

    client = get_openai_client()
    if not client:
        return {
            "reply": answer_shop_question_fallback(user_message, summary),
            "engine": "local-fallback",
            "openaiConfigured": False,
            "actionTaken": False,
            "state": state,
        }

    tools = [
        {
            "type": "function",
            "function": {
                "name": "log_khata_entries",
                "description": "Record one or more customer udhaar, naqad cash, or jama/payment entries into the store database and queue WhatsApp/Email receipts.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "entry_text": {
                            "type": "string",
                            "description": "Natural text describing one or multiple transactions, e.g. 'Shahmeer 180, Nimra 500, Mubeen 600' or 'Bilal ne 1000 jama karwaye'",
                        }
                    },
                    "required": ["entry_text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "update_customer_settings",
                "description": "Update a customer's phone number, credit limit (PKR), or monthly due day (1-31).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "customer_name": {"type": "string"},
                        "phone": {"type": "string"},
                        "limit": {"type": "integer"},
                        "due_day": {"type": "integer"},
                    },
                    "required": ["customer_name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "send_soft_payment_reminders",
                "description": "Generate and queue soft payment reminder WhatsApp/Email messages with EasyPaisa & JazzCash details for one customer or all customers with positive balance.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "customer_name": {"type": "string", "description": "Optional customer name; omit to remind all customers with balance > 0."}
                    },
                },
            },
        },
    ]

    system_prompt = (
        "You are the dedicated Smart AI Store Chatbot for Al-Jannat Store (owner: Muhammad Abdullah, University of Lahore project). "
        "STRICT TOPIC RULE: Answer ONLY questions about Al-Jannat Store's products/items, store sales, customer debts (udhaar), payments (jama), credit limits, monthly rankings, and store WhatsApp/payment reminders. "
        "If the user asks anything unrelated to Al-Jannat Store or its products/khata (e.g., general trivia, coding, weather, movies, politics), politely refuse and explain that you only answer questions about Al-Jannat Store products and khata. "
        "You can ALSO execute actions using tools! Whenever the user asks to add/update debt (udhaar), record a payment, save a phone/limit, or send WhatsApp reminders, CALL THE TOOL immediately. "
        "Reply concisely in English or Roman Urdu matching the user's language. "
        "If `whatsappCloudConfigured` is false, state clearly that the WhatsApp receipt link is queued & opened for 1-click send (or background auto-send once WHATSAPP_TOKEN + WHATSAPP_PHONE_ID are added to .env).\n\n"
        f"LIVE STORE DATA:\n{json.dumps(summary, ensure_ascii=False)}"
    )
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    for h in body.history[-8:]:
        messages.append({"role": h.role, "content": h.content})
    messages.append({"role": "user", "content": user_message})

    action_taken = False
    queued_whatsapp: list[dict] = []

    try:
        resp = client.chat.completions.create(
            model=get_openai_model(), messages=messages, tools=tools, tool_choice="auto", temperature=0.2, timeout=15
        )
        msg = resp.choices[0].message

        if msg.tool_calls:
            action_taken = True
            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                args = json.loads(tc.function.arguments or "{}")
                tool_result: dict = {}
                if tc.function.name == "log_khata_entries":
                    res = record_khata_entries(args.get("entry_text", user_message))
                    for e in res["entries"]:
                        queued_whatsapp.append({**e["whatsapp"], "customerName": e["customer"]["name"]})
                    tool_result = {
                        "loggedCount": res["count"],
                        "entries": [
                            {
                                "name": e["customer"]["name"],
                                "amount": e["tx"]["amount"],
                                "type": e["tx"]["type"],
                                "prevBalance": e["prevBalance"],
                                "newBalance": e["newBalance"],
                                "limitBreached": e["limitBreached"],
                                "whatsappStatus": e["whatsapp"]["status"],
                            }
                            for e in res["entries"]
                        ],
                    }
                elif tc.function.name == "update_customer_settings":
                    cname = str(args.get("customer_name", "")).strip()
                    with get_conn() as conn:
                        row = conn.execute("SELECT id, phone, credit_limit, due_day FROM customers WHERE LOWER(name) = LOWER(?)", (cname,)).fetchone()
                        if not row:
                            cid = f"c_{int(time.time() * 1000)}"
                            conn.execute(
                                "INSERT INTO customers (id, name, phone, credit_limit, due_day, last_reminded_month) VALUES (?, ?, ?, ?, ?, '')",
                                (cid, cname, args.get("phone") or "", int(args.get("limit") or 10000), int(args.get("due_day") or 1)),
                            )
                            tool_result = {"created": cname}
                        else:
                            conn.execute(
                                "UPDATE customers SET phone = ?, credit_limit = ?, due_day = ? WHERE id = ?",
                                (
                                    args.get("phone") if args.get("phone") is not None else row["phone"],
                                    int(args.get("limit")) if args.get("limit") is not None else row["credit_limit"],
                                    int(args.get("due_day")) if args.get("due_day") is not None else int(row["due_day"] or 1),
                                    row["id"],
                                ),
                            )
                            tool_result = {"updated": cname}
                elif tc.function.name == "send_soft_payment_reminders":
                    cname = str(args.get("customer_name") or "").strip()
                    with get_conn() as conn:
                        cid = None
                        if cname:
                            row = conn.execute("SELECT id FROM customers WHERE LOWER(name) = LOWER(?)", (cname,)).fetchone()
                            cid = row["id"] if row else None
                        rems = queue_due_reminders_if_needed(conn, force_all=True, target_customer_id=cid)
                        queued_whatsapp.extend(rems)
                        tool_result = {"remindersQueued": len(rems), "customers": [r["customerName"] for r in rems]}

                messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(tool_result, ensure_ascii=False)})

            follow = client.chat.completions.create(model=get_openai_model(), messages=messages, temperature=0.2, max_tokens=450, timeout=15)
            reply = (follow.choices[0].message.content or "").strip()
        else:
            reply = (msg.content or "").strip()

        with get_conn() as conn:
            latest_state = build_state(conn)

        return {
            "reply": reply,
            "engine": "openai",
            "openaiConfigured": True,
            "actionTaken": action_taken,
            "queuedWhatsapp": queued_whatsapp,
            "state": latest_state,
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"OpenAI API error: {exc}")


def transcribe_audio_with_whisper(body: VoiceEntryRequest, raise_on_empty: bool = True) -> str:
    client = get_openai_client()
    if not client:
        raise HTTPException(status_code=400, detail="OPENAI_API_KEY .env file mein set nahi hai.")
    try:
        audio_bytes = base64.b64decode(body.audioBase64)
    except Exception:
        if not raise_on_empty:
            return ""
        raise HTTPException(status_code=400, detail="Invalid audio payload.")
    if len(audio_bytes) < 500:
        if not raise_on_empty:
            return ""
        raise HTTPException(status_code=400, detail="Audio bohot choti hai; dobara bol kar try karein.")

    mime = (body.mimeType or "").lower()
    ext = "wav" if "wav" in mime else "mp3" if "mp3" in mime else "ogg" if "ogg" in mime else "mp4" if "mp4" in mime else "webm"
    audio_file = io.BytesIO(audio_bytes)
    audio_file.name = f"voice_entry.{ext}"

    with get_conn() as conn:
        known = [r["name"] for r in conn.execute("SELECT name FROM customers").fetchall()]
    wa_contacts = get_whatsapp_contact_names()

    merged_names = list(dict.fromkeys(wa_contacts + known + ["Shahmeer", "Nimra", "Mubeen", "Ahmad", "Moiz", "Talha", "Jatt G"]))
    prompt_names = ", ".join(merged_names[:50])
    try:
        tr = client.audio.transcriptions.create(
            model="whisper-1",
            file=audio_file,
            language="ur",
            prompt=f"Al-Jannat Store khata entries in Pakistani Urdu & English (avoid Hindi Devanagari). Customer names: {prompt_names}. Numbers: 100, 180, 500, 1000, rupay, cheeni, atta, jama, wapas, wasool, limit.",
        )
        transcript = (tr.text or "").strip()
    except Exception as exc:
        if not raise_on_empty:
            return ""
        raise HTTPException(status_code=502, detail=f"OpenAI Whisper error: {exc}")

    if not transcript and raise_on_empty:
        raise HTTPException(status_code=400, detail="Awaz samajh nahi aayi, dobara bolein.")
    return transcript


@app.post("/api/transcribe")
def transcribe_only(body: VoiceEntryRequest):
    transcript = transcribe_audio_with_whisper(body, raise_on_empty=False)
    return {"transcript": transcript}


@app.post("/api/ai-voice")
def process_voice_entry(body: VoiceEntryRequest):
    transcript = transcribe_audio_with_whisper(body)
    return record_khata_entries(transcript)


@app.post("/api/customers")
def create_customer(body: CustomerCreateRequest):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Customer name required.")
    with get_conn() as conn:
        if conn.execute("SELECT id FROM customers WHERE LOWER(name) = LOWER(?)", (name,)).fetchone():
            raise HTTPException(status_code=400, detail="Customer already exists.")
        cid = f"c_{int(time.time() * 1000)}"
        conn.execute(
            "INSERT INTO customers (id, name, phone, credit_limit, due_day, last_reminded_month) VALUES (?, ?, ?, ?, ?, '')",
            (cid, name, body.phone.strip(), max(0, body.limit), max(1, min(31, body.dueDay))),
        )
        return build_state(conn)


@app.post("/api/ai-entry")
def create_ai_entry(body: AIEntryRequest):
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Empty entry.")
    return record_khata_entries(body.text)


@app.patch("/api/customers/{customer_id}")
def update_customer(customer_id: str, body: CustomerUpdateRequest):
    with get_conn() as conn:
        row = conn.execute("SELECT id, phone, credit_limit, due_day FROM customers WHERE id = ?", (customer_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Customer not found.")
        new_limit = row["credit_limit"] if body.limit is None else max(0, body.limit)
        new_phone = row["phone"] if body.phone is None else body.phone.strip()
        new_due = int(row["due_day"] or 1) if body.dueDay is None else max(1, min(31, body.dueDay))
        conn.execute(
            "UPDATE customers SET credit_limit = ?, phone = ?, due_day = ? WHERE id = ?",
            (new_limit, new_phone, new_due, customer_id),
        )
        return build_state(conn)


@app.patch("/api/customers/{customer_id}/limit")
def update_customer_limit(customer_id: str, body: CustomerUpdateRequest):
    return update_customer(customer_id, body)


@app.put("/api/payment-settings")
def update_payment_settings(body: PaymentSettingsRequest):
    with get_conn() as conn:
        conn.execute(
            "UPDATE store_settings SET owner_name = ?, easypaisa_number = ?, jazzcash_number = ? WHERE id = 1",
            (body.ownerName.strip() or DEFAULT_PAYMENT_OWNER, body.easypaisa.strip(), body.jazzcash.strip()),
        )
        return build_state(conn)


@app.post("/api/reminders/run")
def run_reminders(customer_id: Optional[str] = None, force_all: bool = True):
    with get_conn() as conn:
        created = queue_due_reminders_if_needed(conn, force_all=force_all, target_customer_id=customer_id)
        return {"count": len(created), "reminders": created, "state": build_state(conn)}


@app.get("/api/whatsapp/status")
def whatsapp_web_status():
    st = get_whatsapp_web_status()
    if st.get("loggedIn"):
        with get_conn() as conn:
            pending = conn.execute(
                "SELECT id, customer_name, phone, message FROM whatsapp_logs WHERE status = 'qr_pending' ORDER BY rowid ASC LIMIT 5"
            ).fetchall()
            for row in pending:
                new_status, _ = send_via_whatsapp_web(row["customer_name"], row["phone"], row["message"])
                conn.execute("UPDATE whatsapp_logs SET status = ? WHERE id = ?", (new_status, row["id"]))
    return st


@app.post("/api/whatsapp/connect")
def whatsapp_web_connect():
    return launch_whatsapp_web()


@app.post("/api/whatsapp/send/{log_id}")
def retry_whatsapp_send(log_id: str):
    with get_conn() as conn:
        row = conn.execute("SELECT id, customer_name, phone, message FROM whatsapp_logs WHERE id = ?", (log_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="WhatsApp log not found.")
        status = send_whatsapp_cloud_if_configured(row["phone"], row["message"])
        detail = "Sent via Cloud API"
        if status != "sent_cloud":
            status, detail = send_via_whatsapp_web(row["customer_name"], row["phone"], row["message"])
        conn.execute("UPDATE whatsapp_logs SET status = ? WHERE id = ?", (status, log_id))
        return {"status": status, "detail": detail, "state": build_state(conn)}


@app.post("/api/whatsapp/mark-sent/{log_id}")
def mark_whatsapp_sent(log_id: str):
    with get_conn() as conn:
        conn.execute("UPDATE whatsapp_logs SET status = 'opened_whatsapp' WHERE id = ?", (log_id,))
        return build_state(conn)


@app.post("/api/reset")
def reset_demo():
    with get_conn() as conn:
        conn.execute("DELETE FROM email_logs")
        conn.execute("DELETE FROM whatsapp_logs")
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM customers")
        seed_db(conn)
        return build_state(conn)
