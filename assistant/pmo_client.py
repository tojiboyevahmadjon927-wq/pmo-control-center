"""Доступ к PMO Control Center (дашборд Turon Telecom) через его HTTP API.

Бот входит в дашборд под отдельной учётной записью (PMO_USERNAME / PMO_PASSWORD)
так же, как человек в браузере, и видит ровно то, что разрешено этой роли.
Удалять задачи и проекты бот не может: в этом модуле нет таких вызовов.
"""
import os
import threading
from datetime import date, datetime, timedelta

import httpx

PMO_URL = os.getenv("PMO_URL", "").rstrip("/")
PMO_USERNAME = os.getenv("PMO_USERNAME", "")
PMO_PASSWORD = os.getenv("PMO_PASSWORD", "")

STATUS_RU = {"todo": "к выполнению", "inprogress": "в работе", "done": "готово"}
PROJECT_STATUS_RU = {
    "on_track": "по плану", "at_risk": "под риском", "critical": "критично",
    "paused": "на паузе", "done": "завершён",
}

_lock = threading.Lock()
_token: str | None = None


def enabled() -> bool:
    return bool(PMO_URL and PMO_USERNAME and PMO_PASSWORD)


class PMOError(Exception):
    pass


def _login(client: httpx.Client) -> str:
    r = client.post(f"{PMO_URL}/api/login", json={"name": PMO_USERNAME, "password": PMO_PASSWORD})
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise PMOError(f"вход в дашборд не удался ({data.get('error')}), проверьте PMO_USERNAME и PMO_PASSWORD")
    return data["token"]


def _request(method: str, path: str, json_body=None) -> dict:
    """Запрос к API. Сессии дашборда живут в памяти сервера, поэтому при 401 входим заново."""
    global _token
    if not enabled():
        raise PMOError("дашборд не подключён: заполните PMO_URL, PMO_USERNAME и PMO_PASSWORD в .env")
    with _lock, httpx.Client(timeout=20) as client:
        for attempt in range(2):
            if not _token:
                _token = _login(client)
            r = client.request(method, f"{PMO_URL}{path}", json=json_body,
                               headers={"Authorization": f"Bearer {_token}"})
            if r.status_code == 401 and attempt == 0:
                _token = None
                continue
            if r.status_code == 403:
                raise PMOError("у учётной записи бота нет прав на это действие в дашборде")
            r.raise_for_status()
            data = r.json()
            if not data.get("ok"):
                raise PMOError(data.get("error") or "дашборд вернул ошибку")
            return data
    raise PMOError("не удалось войти в дашборд")


def _day(value) -> str:
    """Дата из API бывает '2026-07-01' или '2026-07-01T00:00:00.000Z' (MySQL). Берём YYYY-MM-DD."""
    s = str(value or "").strip()
    return s[:10] if len(s) >= 10 and s[4] == "-" else ""


def _parse_day(value) -> date | None:
    s = _day(value)
    try:
        return datetime.strptime(s, "%Y-%m-%d").date() if s else None
    except ValueError:
        return None


def _load() -> tuple[list, list]:
    data = _request("GET", "/api/data")
    projects = [p for p in data.get("projects", []) if not p.get("deleted")]
    return projects, data.get("tasks", [])


def _task_line(t: dict, names: dict, today: date) -> str:
    dl = _parse_day(t.get("deadline"))
    late = ""
    if dl and dl < today and t.get("status") != "done":
        late = f" | ПРОСРОЧЕНО на {(today - dl).days} дн."
    prog = f" | {t['progress']}%" if t.get("progress") not in (None, "") else ""
    return (
        f"- #{t['id']} {t.get('title', '')} | {names.get(t.get('projectId'), '—')} | "
        f"{t.get('owner') or 'без ответственного'} | {STATUS_RU.get(t.get('status'), t.get('status'))} | "
        f"приоритет {t.get('priority', 'medium')} | дедлайн {_day(t.get('deadline')) or '—'}{prog}{late}"
    )


# ---------- Чтение ----------

def dashboard(today: date) -> str:
    projects, tasks = _load()
    names = {p["id"]: p.get("name", "") for p in projects}
    active = [t for t in tasks if t.get("status") != "done"]
    overdue = [t for t in active if (d := _parse_day(t.get("deadline"))) and d < today]
    week = [t for t in active if (d := _parse_day(t.get("deadline"))) and today <= d <= today + timedelta(days=7)]
    load: dict[str, int] = {}
    for t in active:
        load[t.get("owner") or "без ответственного"] = load.get(t.get("owner") or "без ответственного", 0) + 1

    lines = ["ПРОДУКТЫ:"]
    for p in projects:
        kpis = "; ".join(
            f"{k.get('name')}: план {k.get('plan')} / факт {k.get('fact')}" for k in (p.get("kpis") or [])[:4]
        )
        lines.append(
            f"- id={p['id']} {p.get('name')} | {PROJECT_STATUS_RU.get(p.get('status'), p.get('status'))} | "
            f"прогресс {p.get('progress', 0)}% | владелец {p.get('owner') or '—'} | North Star: {p.get('northStar') or '—'}"
            + (f" | KPI: {kpis}" if kpis else "")
        )
    lines.append(
        f"\nЗАДАЧИ: всего {len(tasks)}, в работе {sum(t.get('status') == 'inprogress' for t in tasks)}, "
        f"к выполнению {sum(t.get('status') == 'todo' for t in tasks)}, готово {sum(t.get('status') == 'done' for t in tasks)}, "
        f"просрочено {len(overdue)}"
    )
    if overdue:
        lines.append("\nПРОСРОЧЕННЫЕ:")
        lines += [_task_line(t, names, today) for t in sorted(overdue, key=lambda t: _day(t.get("deadline")))[:20]]
    if week:
        lines.append("\nДЕДЛАЙНЫ НА 7 ДНЕЙ:")
        lines += [_task_line(t, names, today) for t in sorted(week, key=lambda t: _day(t.get("deadline")))[:20]]
    if load:
        lines.append("\nЗАГРУЗКА (активные задачи): " + ", ".join(
            f"{k}: {v}" for k, v in sorted(load.items(), key=lambda x: -x[1])))
    return "\n".join(lines)


def tasks(today: date, status: str = "", owner: str = "", project: str = "", overdue_only: bool = False,
          limit: int = 40) -> str:
    projects, items = _load()
    names = {p["id"]: p.get("name", "") for p in projects}
    if status and status != "all":
        items = [t for t in items if t.get("status") == status]
    if owner:
        items = [t for t in items if owner.lower() in (t.get("owner") or "").lower()]
    if project:
        pid = {p["id"] for p in projects if project.lower() in (p.get("name") or "").lower() or str(p["id"]) == project}
        items = [t for t in items if t.get("projectId") in pid]
    if overdue_only:
        items = [t for t in items if t.get("status") != "done"
                 and (d := _parse_day(t.get("deadline"))) and d < today]
    if not items:
        return "Задач не найдено."
    items = sorted(items, key=lambda t: _day(t.get("deadline")) or "9999")
    more = f"\n... ещё {len(items) - limit}" if len(items) > limit else ""
    return "\n".join(_task_line(t, names, today) for t in items[:limit]) + more


# ---------- Запись (без удаления) ----------

def create_task(title: str, owner: str, project: str, deadline: str, priority: str, sprint: str,
                description: str) -> str:
    projects, _ = _load()
    project_id = None
    if project:
        match = [p for p in projects if project.lower() in (p.get("name") or "").lower() or str(p["id"]) == project]
        if not match:
            return "Продукт не найден. Есть: " + ", ".join(f"{p['id']}={p.get('name')}" for p in projects)
        project_id = match[0]["id"]
    if deadline and not _parse_day(deadline):
        return "Дедлайн нужен в формате ГГГГ-ММ-ДД."
    body = {
        "title": title.strip(), "owner": owner.strip(), "projectId": project_id,
        "deadline": _day(deadline), "priority": priority if priority in ("high", "medium", "low") else "medium",
        "sprint": sprint.strip(), "desc": description.strip(), "status": "todo",
    }
    t = _request("POST", "/api/tasks", body)["task"]
    return f"Задача создана: #{t['id']} «{t['title']}»."


def update_task(task_id: int, status: str = "", progress: int = -1, deadline: str = "", owner: str = "",
                priority: str = "") -> str:
    _, items = _load()
    t = next((x for x in items if x.get("id") == task_id), None)
    if not t:
        return f"Задача #{task_id} не найдена или недоступна учётной записи бота."
    changes = []
    if status:
        if status not in STATUS_RU:
            return "Статус может быть только todo, inprogress или done."
        t["status"] = status
        changes.append(f"статус: {STATUS_RU[status]}")
    if 0 <= progress <= 100:
        t["progress"] = progress
        changes.append(f"прогресс: {progress}%")
    if deadline:
        if not _parse_day(deadline):
            return "Дедлайн нужен в формате ГГГГ-ММ-ДД."
        t["deadline"] = _day(deadline)
        changes.append(f"дедлайн: {t['deadline']}")
    if owner:
        t["owner"] = owner.strip()
        changes.append(f"ответственный: {t['owner']}")
    if priority:
        if priority not in ("high", "medium", "low"):
            return "Приоритет может быть только high, medium или low."
        t["priority"] = priority
        changes.append(f"приоритет: {priority}")
    if not changes:
        return "Нечего менять."
    t["deadline"] = _day(t.get("deadline"))
    # POST /api/data делает upsert по id: отправляем только эту задачу, остальные данные не трогаются.
    resp = _request("POST", "/api/data", {"tasks": [t]})
    if resp.get("warning"):
        return f"Дашборд не сохранил изменения: {resp['warning']}"
    return f"Задача #{task_id} «{t.get('title')}» обновлена ({', '.join(changes)})."
