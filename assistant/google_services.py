"""Доступ к Gmail, Календарю, Drive и Google Sheets (только чтение).

При первом запуске откроется браузер для входа в Google. После входа
появится файл token.json — это ваш личный ключ доступа, никому его не отправляйте.
"""
import base64
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# Только чтение. Бот не может ничего отправить, изменить или удалить.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]

HERE = os.path.dirname(os.path.abspath(__file__))
# На Mac секреты лежат рядом с кодом; в Docker их кладут в отдельную папку (SECRETS_DIR).
SECRETS_DIR = os.getenv("SECRETS_DIR") or HERE
CREDENTIALS_FILE = os.path.join(SECRETS_DIR, "credentials.json")
TOKEN_FILE = os.path.join(SECRETS_DIR, "token.json")
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Tashkent"))


def get_credentials() -> Credentials:
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
        os.chmod(TOKEN_FILE, 0o600)
    return creds


_services = {}


def _svc(name: str, version: str):
    key = (name, version)
    if key not in _services:
        _services[key] = build(name, version, credentials=get_credentials(), cache_discovery=False)
    return _services[key]


# ---------- Календарь ----------

def calendar_events(days_ahead: int = 1) -> str:
    now = datetime.now(TZ)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=max(1, days_ahead))
    res = _svc("calendar", "v3").events().list(
        calendarId="primary",
        timeMin=start.isoformat(),
        timeMax=end.isoformat(),
        singleEvents=True,
        orderBy="startTime",
        maxResults=50,
    ).execute()
    items = res.get("items", [])
    if not items:
        return "Встреч нет."
    lines = []
    for e in items:
        s = e["start"].get("dateTime", e["start"].get("date"))
        attendees = ", ".join(a.get("email", "") for a in e.get("attendees", [])[:8])
        lines.append(f"- {s} | {e.get('summary', '(без названия)')} | участники: {attendees or '—'}")
    return "\n".join(lines)


# ---------- Gmail ----------

def gmail_search(query: str, max_results: int = 10) -> str:
    g = _svc("gmail", "v1")
    res = g.users().messages().list(userId="me", q=query, maxResults=min(max_results, 25)).execute()
    msgs = res.get("messages", [])
    if not msgs:
        return "Писем не найдено."
    lines = []
    for m in msgs:
        full = g.users().messages().get(
            userId="me", id=m["id"], format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()
        h = {x["name"]: x["value"] for x in full["payload"].get("headers", [])}
        lines.append(
            f"- id={m['id']} | {h.get('Date', '')} | от: {h.get('From', '')} | "
            f"тема: {h.get('Subject', '')} | {full.get('snippet', '')[:200]}"
        )
    return "\n".join(lines)


def _extract_text(payload) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "ignore")
    for part in payload.get("parts", []) or []:
        t = _extract_text(part)
        if t:
            return t
    return ""


def gmail_read(message_id: str) -> str:
    m = _svc("gmail", "v1").users().messages().get(userId="me", id=message_id, format="full").execute()
    h = {x["name"]: x["value"] for x in m["payload"].get("headers", [])}
    body = _extract_text(m["payload"]) or m.get("snippet", "")
    return f"От: {h.get('From')}\nКому: {h.get('To')}\nДата: {h.get('Date')}\nТема: {h.get('Subject')}\n\n{body[:8000]}"


# ---------- Drive и таблицы ----------

def drive_search(name_contains: str, max_results: int = 10) -> str:
    safe = name_contains.replace("\\", "\\\\").replace("'", "\\'")
    res = _svc("drive", "v3").files().list(
        q=f"name contains '{safe}' and trashed = false",
        pageSize=min(max_results, 25),
        fields="files(id,name,mimeType,modifiedTime,webViewLink)",
        orderBy="modifiedTime desc",
    ).execute()
    files = res.get("files", [])
    if not files:
        return "Файлов не найдено."
    return "\n".join(
        f"- id={f['id']} | {f['name']} | {f['mimeType'].split('.')[-1]} | изменён {f['modifiedTime'][:10]} | {f.get('webViewLink', '')}"
        for f in files
    )


def sheet_read(spreadsheet_id: str, range_a1: str = "") -> str:
    sheets = _svc("sheets", "v4").spreadsheets()
    meta = sheets.get(spreadsheetId=spreadsheet_id, fields="sheets.properties.title").execute()
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    rng = range_a1 or (titles[0] if titles else "A1:Z200")
    vals = sheets.values().get(spreadsheetId=spreadsheet_id, range=rng).execute().get("values", [])
    rows = ["\t".join(str(c) for c in r) for r in vals[:300]]
    more = f"\n... ещё {len(vals) - 300} строк" if len(vals) > 300 else ""
    return f"Листы: {', '.join(titles)}\nДиапазон: {rng}\n\n" + "\n".join(rows) + more
