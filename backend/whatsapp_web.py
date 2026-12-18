from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
WA_PROFILE_DIR = BASE_DIR / "whatsapp_profile"
CDP_PORT = 9222
_CDP_LOCK = threading.Lock()
_WA_CONTACTS_CACHE: dict = {"ts": 0.0, "names": []}

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _find_edge() -> Optional[str]:
    for p in EDGE_PATHS:
        if Path(p).exists():
            return p
    return None


def _get_cdp_targets() -> list[dict]:
    for _ in range(2):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json", timeout=3.5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            time.sleep(0.25)
    return []


def _find_whatsapp_target() -> Optional[dict]:
    for t in _get_cdp_targets():
        if t.get("type") == "page" and "web.whatsapp.com" in (t.get("url") or ""):
            return t
    return None


class _CDPClient:
    """Minimal RFC-6455 WebSocket client for Chrome/Edge DevTools Protocol (no external deps)."""

    def __init__(self, ws_url: str, timeout: float = 12.0) -> None:
        m = re.match(r"^ws://([^/:]+):(\d+)(/.*)$", ws_url)
        if not m:
            raise ValueError(f"Unsupported ws_url: {ws_url}")
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            buf += chunk
        self._extra = buf.split(b"\r\n\r\n", 1)[1]
        self._msg_id = 0

    def _recv_exact(self, n: int) -> bytes:
        data = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            data.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("WebSocket connection closed")
            data.extend(chunk)
        return bytes(data)

    def _send_text(self, payload: str) -> None:
        raw = payload.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(raw)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(raw))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> tuple[int, bytes]:
        b1, b2 = self._recv_exact(2)
        opcode = b1 & 0x0F
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        if b2 & 0x80:
            mask = self._recv_exact(4)
            payload = bytearray(self._recv_exact(length))
            for i in range(length):
                payload[i] ^= mask[i % 4]
            return opcode, bytes(payload)
        return opcode, self._recv_exact(length)

    def call(self, method: str, params: Optional[dict] = None) -> dict:
        self._msg_id += 1
        cid = self._msg_id
        self._send_text(json.dumps({"id": cid, "method": method, "params": params or {}}))
        while True:
            opcode, data = self._recv_frame()
            if opcode == 0x8:
                raise ConnectionError("WebSocket closed by browser")
            if opcode == 0x9:
                # Ping -> Pong
                continue
            if opcode != 0x1:
                continue
            msg = json.loads(data.decode("utf-8"))
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})

    def eval_js(self, expr: str):
        res = self.call(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        return res.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def launch_whatsapp_web(activate: bool = True) -> dict:
    existing = _find_whatsapp_target()
    if existing:
        if activate:
            try:
                cdp = _CDPClient(existing["webSocketDebuggerUrl"], timeout=4.0)
                cdp.call("Target.activateTarget", {"targetId": existing["id"]})
                cdp.close()
            except Exception:
                pass
        return get_whatsapp_web_status()

    edge = _find_edge()
    if not edge:
        return {"connected": False, "loggedIn": False, "state": "edge_not_found"}

    WA_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        edge,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={WA_PROFILE_DIR}",
        "--new-window",
        "https://web.whatsapp.com",
    ]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(12):
        time.sleep(0.5)
        if _find_whatsapp_target():
            break
    return get_whatsapp_web_status()


def ensure_whatsapp_web_ready(wait_seconds: float = 8.0) -> dict:
    """If Edge WhatsApp Web is closed but a profile exists, auto-launch and wait briefly for #pane-side."""
    st = get_whatsapp_web_status()
    if st.get("loggedIn"):
        return st
    if not st.get("connected") and (WA_PROFILE_DIR / "Default").exists():
        st = launch_whatsapp_web(activate=False)
        deadline = time.time() + wait_seconds
        while time.time() < deadline and not st.get("loggedIn"):
            time.sleep(0.8)
            st = get_whatsapp_web_status()
            if st.get("state") == "qr_pending" and time.time() + 2.0 < deadline:
                # Give SPA a couple seconds to transition from QR spinner to #pane-side if already paired
                continue
    return st


def get_whatsapp_web_status() -> dict:
    with _CDP_LOCK:
        target = _find_whatsapp_target()
        if not target or not target.get("webSocketDebuggerUrl"):
            return {"connected": False, "loggedIn": False, "state": "not_connected"}

        cdp = None
        try:
            cdp = _CDPClient(target["webSocketDebuggerUrl"], timeout=4.0)
            logged_in = bool(
                cdp.eval_js(
                    "Boolean((document.querySelector('#pane-side') || document.querySelector('[data-testid=\"chat-list\"]')) && document.querySelector('#side input[data-tab=\"3\"], input[aria-label*=\"Search\"], #side [contenteditable=\"true\"]'))"
                )
            )
            return {
                "connected": True,
                "loggedIn": logged_in,
                "state": "ready" if logged_in else "qr_pending",
            }
        except Exception:
            return {"connected": False, "loggedIn": False, "state": "not_connected"}
        finally:
            if cdp:
                cdp.close()


def get_whatsapp_contact_names(max_age_sec: float = 60.0) -> list[str]:
    """Return cached non-group chat/contact names from WhatsApp Web #pane-side for Whisper/AI accuracy."""
    now = time.time()
    if now - _WA_CONTACTS_CACHE["ts"] < max_age_sec and _WA_CONTACTS_CACHE["names"]:
        return list(_WA_CONTACTS_CACHE["names"])

    with _CDP_LOCK:
        target = _find_whatsapp_target()
        if not target or not target.get("webSocketDebuggerUrl"):
            return list(_WA_CONTACTS_CACHE["names"])
        cdp = None
        try:
            cdp = _CDPClient(target["webSocketDebuggerUrl"], timeout=4.0)
            names = cdp.eval_js(
                """(() => {
                  const pane = document.querySelector('#pane-side');
                  if (!pane) return [];
                  const rows = Array.from(pane.querySelectorAll('[role="listitem"], [role="row"], [data-testid="cell-frame-container"]'));
                  const seen = new Set();
                  const out = [];
                  for (const row of rows) {
                    const titleEl = row.querySelector('span[title]');
                    if (!titleEl) continue;
                    const title = (titleEl.getAttribute('title') || '').trim();
                    if (!title || title.includes('\\n') || seen.has(title)) continue;
                    if (row.querySelector('[data-icon*="group"], [data-icon="default-group"]')) continue;
                    const preview = Array.from(row.querySelectorAll('span[title]')).slice(1).map(s => s.getAttribute('title') || '').join(' ');
                    const firstLine = preview.split('\\n')[0] || '';
                    if (/^[A-Za-z0-9\\u0600-\\u06FF\\s.+]{2,25}:\\s/.test(firstLine) && !firstLine.startsWith('You:')) continue;
                    seen.add(title);
                    out.push(title);
                  }
                  return out.slice(0, 60);
                })()"""
            )
            if isinstance(names, list) and names:
                _WA_CONTACTS_CACHE["ts"] = time.time()
                _WA_CONTACTS_CACHE["names"] = [str(n).strip() for n in names if str(n).strip()]
        except Exception:
            pass
        finally:
            if cdp:
                cdp.close()
    return list(_WA_CONTACTS_CACHE["names"])


def send_via_whatsapp_web(customer_name: str, phone: str, message: str) -> tuple[str, str]:
    """
    Search customer by phone (if present) or exact/partial name in the connected WhatsApp Web session,
    open their chat, and send the message automatically.
    Returns (status_code, detail_message).
    """
    target = _find_whatsapp_target()
    if not target or not target.get("webSocketDebuggerUrl"):
        st = ensure_whatsapp_web_ready(wait_seconds=12.0)
        if not st.get("connected"):
            return "ready_wa_link", "WhatsApp Web window connect nahi hai."
        if not st.get("loggedIn"):
            return "qr_pending", "WhatsApp Web mein QR code scan karein."
        target = _find_whatsapp_target()
        if not target or not target.get("webSocketDebuggerUrl"):
            return "ready_wa_link", "WhatsApp Web target nahi mila."

    with _CDP_LOCK:
        cdp = None
        was_minimized = False
        win_id = None
        try:
            cdp = _CDPClient(target["webSocketDebuggerUrl"], timeout=20.0)
            try:
                win_info = cdp.call("Browser.getWindowForTarget", {"targetId": target["id"]})
                win_id = win_info.get("windowId")
                if win_info.get("bounds", {}).get("windowState") == "minimized" and win_id is not None:
                    was_minimized = True
                    cdp.call("Browser.setWindowBounds", {"windowId": win_id, "bounds": {"windowState": "normal"}})
                    time.sleep(0.35)
            except Exception:
                pass

            logged_in = bool(
                cdp.eval_js(
                    "Boolean(document.querySelector('#pane-side') || document.querySelector('[data-testid=\"chat-list\"]'))"
                )
            )
            if not logged_in:
                return "qr_pending", "WhatsApp Web mein QR code scan karein."

            # Build candidate search terms: normalized PK phone variants, exact name, and common Urdu->Roman alias
            digits = re.sub(r"\D", "", phone or "")
            search_terms: list[str] = []
            if digits:
                if digits.startswith("92") and len(digits) >= 12:
                    search_terms.append("0" + digits[2:])
                search_terms.append(digits)
            clean_name = customer_name.strip()
            if clean_name:
                search_terms.append(clean_name)
            urdu_aliases = {"احمد": "Ahmad", "شاہمیر": "Shahmeer", "عثمان": "Usman", "بلال": "Bilal", "کاشف": "Kashif", "طلحہ": "Talha", "عاقب": "Aaqib", "فیضان": "Faizan"}
            if clean_name in urdu_aliases:
                search_terms.append(urdu_aliases[clean_name])
            if clean_name.lower() == "shahmeer":
                search_terms.append("Shamir")
            if clean_name.lower() == "aaqib":
                search_terms.append("Aqib")

            matched_title = None
            last_hit_rect = None
            for term in search_terms:
                if not term:
                    continue
                focused = bool(
                    cdp.eval_js(
                        """(() => {
                          const el = document.querySelector('#side input[data-tab="3"]')
                            || document.querySelector('input[aria-label*="Search"]')
                            || document.querySelector('div[contenteditable="true"][data-tab="3"]')
                            || document.querySelector('#side [role="textbox"]');
                          if (!el) return false;
                          el.focus();
                          if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
                            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                            setter.call(el, '');
                            el.dispatchEvent(new Event('input', { bubbles: true }));
                          } else {
                            document.execCommand('selectAll', false, null);
                            document.execCommand('delete', false, null);
                          }
                          return true;
                        })()"""
                    )
                )
                if not focused:
                    print(f"[WA_WEB] {customer_name}: search_box_missing", flush=True)
                    return "ready_wa_link", "WhatsApp Web search box nahi mila."

                cdp.call("Input.insertText", {"text": term})
                # Let WhatsApp Web filter debounce finish so row coordinates don't shift right before clicking
                time.sleep(0.45)

                hit_rect = None
                for _ in range(10):
                    time.sleep(0.25)
                    hit_rect = cdp.eval_js(
                        f"""(() => {{
                          const targetTerm = {json.dumps(term.lower())};
                          const targetName = {json.dumps(clean_name.lower())};
                          const pane = document.querySelector('#pane-side');
                          if (!pane) return null;

                          // Stop before "Groups in common" or "Messages" sections so we NEVER click groups or message previews
                          let cutoffY = Infinity;
                          const allEls = Array.from(pane.querySelectorAll('div, span'));
                          for (const el of allEls) {{
                            const txt = (el.innerText || '').trim().toLowerCase();
                            if (txt === 'groups in common' || txt === 'messages') {{
                              const r = el.getBoundingClientRect();
                              if (r.top > 0 && r.top < cutoffY) cutoffY = r.top;
                            }}
                          }}

                          const rows = Array.from(pane.querySelectorAll('[role="listitem"], [role="row"], [data-testid="cell-frame-container"]'));
                          const candidates = [];
                          for (const row of rows) {{
                            const rr = row.getBoundingClientRect();
                            if (!rr.width || !rr.height || rr.top >= cutoffY) continue;
                            // ONLY inspect the FIRST span[title] inside a row (contact/chat header), never message preview spans
                            const firstSpan = row.querySelector('span[title]');
                            if (!firstSpan) continue;
                            const rawTitle = (firstSpan.getAttribute('title') || '').trim();
                            if (!rawTitle || rawTitle.includes('\\n')) continue;
                            const lowerTitle = rawTitle.toLowerCase();
                            if (lowerTitle.includes('also in this group')) continue;
                            const r = firstSpan.getBoundingClientRect();
                            if (!r.width || !r.height) continue;
                            candidates.push({{
                              rawTitle,
                              lowerTitle,
                              x: r.left + r.width / 2,
                              y: r.top + r.height / 2,
                            }});
                          }}

                          // Priority 1: Exact case-insensitive contact title match
                          let chosen = candidates.find(c => c.lowerTitle === targetTerm || (targetName && c.lowerTitle === targetName));

                          // Priority 2: Word-boundary match in contact name (e.g. "Aqib UOL" for "Aqib", NEVER inside unrelated words/messages)
                          if (!chosen) {{
                            const esc = (s) => s.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&');
                            const reTerm = new RegExp('(^|\\\\b)' + esc(targetTerm) + '(\\\\b|$)', 'i');
                            const reName = targetName ? new RegExp('(^|\\\\b)' + esc(targetName) + '(\\\\b|$)', 'i') : null;
                            chosen = candidates.find(c => reTerm.test(c.rawTitle) || (reName && reName.test(c.rawTitle)));
                          }}

                          // Priority 3: Exact phone-number search top contact
                          if (!chosen && {json.dumps(bool(digits and term == search_terms[0]))} && candidates.length) {{
                            chosen = candidates[0];
                          }}

                          if (!chosen) return null;
                          return {{ x: chosen.x, y: chosen.y, title: chosen.rawTitle }};
                        }})()"""
                    )
                    if hit_rect:
                        break

                if hit_rect:
                    last_hit_rect = hit_rect
                    cdp.call(
                        "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": hit_rect["x"], "y": hit_rect["y"], "button": "left", "clickCount": 1},
                    )
                    cdp.call(
                        "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": hit_rect["x"], "y": hit_rect["y"], "button": "left", "clickCount": 1},
                    )
                    matched_title = hit_rect.get("title") or customer_name
                    break

            if not matched_title:
                cdp.eval_js(
                    """(() => {
                      const clr = document.querySelector('button[aria-label="Cancel search"], span[data-icon="x-alt"]')?.closest('button');
                      if (clr) clr.click();
                    })()"""
                )
                print(f"[WA_WEB] {customer_name}: contact_not_found", flush=True)
                return "contact_not_found", f"WhatsApp contacts mein '{customer_name}' nahi mila."

            compose_rect = None
            for attempt in range(20):
                time.sleep(0.25)
                if attempt in (6, 12):
                    try:
                        cdp.call("Target.activateTarget", {"targetId": target["id"]})
                    except Exception:
                        pass
                    if last_hit_rect:
                        cdp.call(
                            "Input.dispatchMouseEvent",
                            {"type": "mousePressed", "x": last_hit_rect["x"], "y": last_hit_rect["y"], "button": "left", "clickCount": 1},
                        )
                        cdp.call(
                            "Input.dispatchMouseEvent",
                            {"type": "mouseReleased", "x": last_hit_rect["x"], "y": last_hit_rect["y"], "button": "left", "clickCount": 1},
                        )
                compose_rect = cdp.eval_js(
                    """(() => {
                      const box = document.querySelector('footer div[contenteditable="true"][data-tab="10"]')
                        || document.querySelector('#main footer div[role="textbox"][contenteditable="true"]')
                        || document.querySelector('footer div[contenteditable="true"]')
                        || document.querySelector('[aria-placeholder="Type a message"]');
                      if (!box) return null;
                      const r = box.getBoundingClientRect();
                      if (!r.width || !r.height) return null;
                      box.focus();
                      return { x: r.left + Math.min(40, r.width / 2), y: r.top + r.height / 2 };
                    })()"""
                )
                if compose_rect:
                    break
            if not compose_rect:
                print(f"[WA_WEB] {customer_name}: compose_box_missing", flush=True)
                return "ready_wa_link", "WhatsApp message box open nahi hua."

            cdp.call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": compose_rect["x"], "y": compose_rect["y"], "button": "left", "clickCount": 1},
            )
            cdp.call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": compose_rect["x"], "y": compose_rect["y"], "button": "left", "clickCount": 1},
            )
            time.sleep(0.15)

            lines = message.split("\n")
            for idx, line in enumerate(lines):
                if line:
                    cdp.call("Input.insertText", {"text": line})
                if idx < len(lines) - 1:
                    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "modifiers": 8})
                    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "modifiers": 8})

            time.sleep(0.2)
            send_rect = cdp.eval_js(
                """(() => {
                  const btn = document.querySelector('footer button[aria-label="Send"]')
                    || document.querySelector('button[aria-label="Send"]')
                    || document.querySelector('[data-testid="compose-btn-send"]')
                    || document.querySelector('span[data-icon="wds-ic-send-filled"]')?.closest('button')
                    || document.querySelector('span[data-icon="send"]')?.closest('button');
                  if (!btn) return null;
                  const r = btn.getBoundingClientRect();
                  return r.width && r.height ? { x: r.left + r.width / 2, y: r.top + r.height / 2 } : null;
                })()"""
            )
            if send_rect:
                cdp.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": send_rect["x"], "y": send_rect["y"], "button": "left", "clickCount": 1},
                )
                cdp.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": send_rect["x"], "y": send_rect["y"], "button": "left", "clickCount": 1},
                )
            else:
                cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
                cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})

            time.sleep(0.3)
            cdp.eval_js(
                """(() => {
                  const clr = document.querySelector('button[aria-label="Cancel search"], span[data-icon="x-alt"]')?.closest('button');
                  if (clr) clr.click();
                })()"""
            )
            print(f"[WA_WEB] {customer_name}: sent to '{matched_title}'", flush=True)
            return "sent_whatsapp_web", f"WhatsApp Web se '{matched_title}' ko message send ho gaya!"
        except Exception as exc:
            print(f"[WA_WEB] {customer_name}: exception {exc}", flush=True)
            return "ready_wa_link", f"WhatsApp Web error: {exc}"
        finally:
            if cdp:
                cdp.close()
