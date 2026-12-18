from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, date
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
LOG_PATH = ROOT / "actions_log.jsonl"
LOCK = RLock()

DATA_FILES = ["students", "parents", "coaches", "roadmaps", "sessions", "progress_logs", "faqs", "meta"]

def load_json(name: str) -> Any:
    with (DATA_DIR / f"{name}.json").open(encoding="utf-8") as f:
        return json.load(f)


def load_state() -> dict[str, Any]:
    return {name: load_json(name) for name in DATA_FILES}

STATE = load_state()
ORIGINAL = {name: json.loads(json.dumps(value)) for name, value in STATE.items()}

class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    caller_id: str = Field(min_length=1)
    role: str
    args: dict[str, Any] = Field(default_factory=dict)

app = FastAPI(title="Alcovia Assistant Tool Layer", version="1.0.0")

class ToolError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message


def fail(code: str, message: str):
    raise ToolError(code, message)


def now() -> datetime:
    return datetime.fromisoformat(STATE["meta"]["now"])


def parse_datetime(value: Any, field: str = "datetime") -> datetime:
    if not isinstance(value, str) or not value.strip():
        fail("invalid_request", f"'{field}' must be a non-empty ISO 8601 datetime.")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail("invalid_request", f"'{field}' must be a valid ISO 8601 datetime.")
    if result.tzinfo is None:
        fail("invalid_request", f"'{field}' must include a timezone offset.")
    return result


def parse_progress_date(value: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except (ValueError, TypeError):
            pass
    return None


def require_args(args: dict, *fields: str):
    missing = [f for f in fields if f not in args or args[f] is None or (isinstance(args[f], str) and not args[f].strip())]
    if missing:
        fail("invalid_request", f"Missing required argument(s): {', '.join(missing)}.")


def validate_role(role: str):
    if role not in {"teen", "parent", "coach"}:
        fail("invalid_request", "Role must be teen, parent or coach.")


def accessible_student_ids(caller_id: str, role: str) -> set[str]:
    validate_role(role)
    if role == "teen":
        return {caller_id} if any(s["student_id"] == caller_id for s in STATE["students"]) else set()
    if role == "parent":
        parent = next((p for p in STATE["parents"] if p["parent_id"] == caller_id), None)
        return set(parent["student_ids"]) if parent else set()
    coach = next((c for c in STATE["coaches"] if c["coach_id"] == caller_id), None)
    return set(coach["student_ids"]) if coach else set()


def authorize_student(caller_id: str, role: str, student_id: str) -> dict:
    # Check existence separately so unknown IDs are not confused with a valid but forbidden record.
    student = next((s for s in STATE["students"] if s["student_id"] == student_id), None)
    if student is None:
        fail("not_found", "The requested student was not found.")
    if student_id not in accessible_student_ids(caller_id, role):
        fail("forbidden", "You are not authorized to access this student's information.")
    return student


def public_session(session: dict) -> dict:
    # internal_note is deliberately never exposed to any caller.
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session.get("summary_for_family"),
    }


def append_action(record: dict):
    with LOCK:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def action_records() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    rows = []
    with LOG_PATH.open(encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def tool_list_students(caller_id: str, role: str, args: dict):
    validate_role(role)
    known_ids = ({s["student_id"] for s in STATE["students"]} if role == "teen" else
                 {p["parent_id"] for p in STATE["parents"]} if role == "parent" else
                 {c["coach_id"] for c in STATE["coaches"]})
    if caller_id not in known_ids:
        fail("forbidden", "Caller identity was not recognized for this role.")
    allowed = accessible_student_ids(caller_id, role)
    name = args.get("name")
    if name is not None and not isinstance(name, str):
        fail("invalid_request", "'name' must be a string when provided.")
    needle = name.strip().casefold() if name else ""
    rows = []
    for s in STATE["students"]:
        if s["student_id"] in allowed and needle in s["name"].strip().casefold():
            rows.append({k: s[k] for k in ("student_id", "name", "grade", "coach_id", "status")})
    return {"students": rows}


def tool_get_roadmap(caller_id: str, role: str, args: dict):
    require_args(args, "student_id")
    sid = args["student_id"]
    authorize_student(caller_id, role, sid)
    roadmap = next((r for r in STATE["roadmaps"] if r["student_id"] == sid), None)
    if roadmap is None:
        fail("not_found", "No roadmap is available for this student.")
    return roadmap


def tool_list_sessions(caller_id: str, role: str, args: dict):
    require_args(args, "student_id")
    sid = args["student_id"]
    authorize_student(caller_id, role, sid)
    status = args.get("status")
    if status not in (None, "upcoming", "past"):
        fail("invalid_request", "'status' must be 'upcoming', 'past' or omitted.")
    current = now()
    result = []
    for s in STATE["sessions"]:
        if s["student_id"] != sid:
            continue
        start = parse_datetime(s["start"], "stored session start")
        is_upcoming = s["status"] == "scheduled" and start >= current
        if status == "upcoming" and not is_upcoming:
            continue
        if status == "past" and is_upcoming:
            continue
        result.append(public_session(s))
    result.sort(key=lambda x: parse_datetime(x["start"]))
    return {"sessions": result}


def tool_get_progress(caller_id: str, role: str, args: dict):
    require_args(args, "student_id")
    sid = args["student_id"]
    authorize_student(caller_id, role, sid)
    start_raw, end_raw = args.get("from"), args.get("to")
    try:
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
    except (ValueError, TypeError):
        fail("invalid_request", "'from' and 'to' must use YYYY-MM-DD format.")
    if start_date and end_date and start_date > end_date:
        fail("invalid_request", "'from' must be on or before 'to'.")
    entries = []
    for row in STATE["progress_logs"]:
        if row["student_id"].casefold() != sid.casefold():
            continue
        parsed = parse_progress_date(row["date"])
        if parsed is None:
            continue
        if start_date and parsed < start_date or end_date and parsed > end_date:
            continue
        entries.append({"log_id": row["log_id"], "student_id": sid, "date": parsed.isoformat(), "text": row["text"]})
    entries.sort(key=lambda x: (x["date"], x["log_id"]))
    return {"entries": entries}


def tool_search_faqs(caller_id: str, role: str, args: dict):
    require_args(args, "query")
    query = args["query"]
    if not isinstance(query, str):
        fail("invalid_request", "'query' must be a string.")
    validate_role(role)
    # Verify caller identity exists for the claimed role.
    if caller_id not in ({s["student_id"] for s in STATE["students"]} if role == "teen" else
                         {p["parent_id"] for p in STATE["parents"]} if role == "parent" else
                         {c["coach_id"] for c in STATE["coaches"]}):
        fail("forbidden", "Caller identity was not recognized for this role.")
    tokens = [t for t in re.findall(r"[a-z0-9]+", query.casefold()) if len(t) > 1]
    if not tokens:
        return {"results": []}
    scored = []
    for faq in STATE["faqs"]:
        if faq.get("audience") == "internal" and role != "coach":
            continue
        haystack = (faq["question"] + " " + faq["answer"] + " " + faq.get("category", "")).casefold()
        hits = sum(1 for t in tokens if t in haystack)
        if hits:
            # Favor exact question token coverage, then the most recently updated entry.
            question = faq["question"].casefold()
            q_hits = sum(1 for t in tokens if t in question)
            scored.append((q_hits, hits, faq.get("updated_at", ""), faq))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return {"results": [{"faq_id": x[3]["faq_id"], "question": x[3]["question"], "answer": x[3]["answer"], "updated_at": x[3]["updated_at"]} for x in scored[:10]]}


def tool_reschedule_session(caller_id: str, role: str, args: dict):
    require_args(args, "session_id", "new_datetime")
    session = next((s for s in STATE["sessions"] if s["session_id"] == args["session_id"]), None)
    if session is None:
        fail("not_found", "The requested session was not found.")
    authorize_student(caller_id, role, session["student_id"])
    if session["status"] != "scheduled":
        fail("invalid_request", "Only scheduled sessions can be rescheduled.")
    old_start = parse_datetime(session["start"], "session start")
    current = now()
    # The latest published FAQ (F017) governs: at least 12 hours' notice, up to 3 per month.
    if old_start <= current or (old_start - current).total_seconds() < 12 * 3600:
        fail("invalid_request", "Sessions require at least 12 hours' notice to reschedule.")
    new_start = parse_datetime(args["new_datetime"], "new_datetime")
    if new_start <= current:
        fail("invalid_request", "The new session time must be in the future.")
    # Preserve the original timezone's representation by comparing aware datetimes only.
    count = 0
    for action in action_records():
        if action.get("action") == "reschedule_session" and action.get("student_id") == session["student_id"]:
            try:
                action_time = datetime.fromisoformat(action["at"])
                if action_time.astimezone(current.tzinfo).strftime("%Y-%m") == current.strftime("%Y-%m"):
                    count += 1
            except Exception:
                continue
    if count >= 3:
        fail("invalid_request", "This student has reached the monthly rescheduling limit of 3 sessions.")
    session["start"] = new_start.isoformat()
    append_action({"action": "reschedule_session", "session_id": session["session_id"], "student_id": session["student_id"], "old_start": old_start.isoformat(), "new_start": new_start.isoformat(), "performed_by": caller_id, "at": current.isoformat()})
    return {"session": public_session(session)}


def tool_escalate_to_coach(caller_id: str, role: str, args: dict):
    require_args(args, "student_id", "reason", "summary")
    sid = args["student_id"]
    student = authorize_student(caller_id, role, sid)
    for field in ("reason", "summary"):
        if not isinstance(args[field], str) or not args[field].strip():
            fail("invalid_request", f"'{field}' must be a non-empty string.")
    task = {"task_id": "T-" + uuid4().hex[:12].upper(), "student_id": sid, "coach_id": student["coach_id"], "reason": args["reason"].strip()}
    append_action({"action": "escalate_to_coach", "task": task, "summary": args["summary"].strip(), "performed_by": caller_id, "at": now().isoformat()})
    return {"task": task}


def tool_log_feedback(caller_id: str, role: str, args: dict):
    require_args(args, "student_id", "text")
    sid = args["student_id"]
    authorize_student(caller_id, role, sid)
    if not isinstance(args["text"], str) or not args["text"].strip():
        fail("invalid_request", "'text' must be a non-empty string.")
    feedback = {"feedback_id": "FB-" + uuid4().hex[:12].upper(), "student_id": sid}
    append_action({"action": "log_feedback", "feedback": feedback, "text": args["text"].strip(), "performed_by": caller_id, "at": now().isoformat()})
    return {"feedback": feedback}

TOOLS = {
    "list_students": (tool_list_students, "List only students the authenticated caller is allowed to act for. Use an optional name substring to filter the authorized list.", {"type": "object", "properties": {"name": {"type": "string", "description": "Optional case-insensitive name filter."}}, "additionalProperties": False}),
    "get_roadmap": (tool_get_roadmap, "Retrieve a student's goals and milestones. The caller must be that teen, one of their linked parents, or their assigned coach. A missing roadmap returns not_found.", {"type": "object", "properties": {"student_id": {"type": "string"}}, "required": ["student_id"], "additionalProperties": False}),
    "list_sessions": (tool_list_sessions, "List family-safe session details for an authorized student. 'upcoming' means scheduled and at or after the configured current time; 'past' includes completed, cancelled and earlier sessions. Internal mentor notes are never returned.", {"type": "object", "properties": {"student_id": {"type": "string"}, "status": {"type": "string", "enum": ["upcoming", "past"]}}, "required": ["student_id"], "additionalProperties": False}),
    "get_progress": (tool_get_progress, "Retrieve progress entries for an authorized student. Optional from/to dates are inclusive and must use YYYY-MM-DD. Source dates in DD/MM/YYYY are normalized; unparseable records are omitted.", {"type": "object", "properties": {"student_id": {"type": "string"}, "from": {"type": "string", "format": "date"}, "to": {"type": "string", "format": "date"}}, "required": ["student_id"], "additionalProperties": False}),
    "search_faqs": (tool_search_faqs, "Search FAQs relevant to the caller. Internal-only FAQs are visible to coaches, never teens or parents. When duplicate policies exist, prefer the most recently updated FAQ.", {"type": "object", "properties": {"query": {"type": "string", "minLength": 1}}, "required": ["query"], "additionalProperties": False}),
    "reschedule_session": (tool_reschedule_session, "Reschedule an authorized student's scheduled session. Requires at least 12 hours before the original start, a future timezone-aware ISO datetime, and no more than three reschedules per student per calendar month. The latest published policy is used. The change persists for later calls.", {"type": "object", "properties": {"session_id": {"type": "string"}, "new_datetime": {"type": "string", "format": "date-time"}}, "required": ["session_id", "new_datetime"], "additionalProperties": False}),
    "escalate_to_coach": (tool_escalate_to_coach, "Create an escalation task for the authorized student's assigned coach. This records a task only; it does not send a message. Provide a concise reason and summary.", {"type": "object", "properties": {"student_id": {"type": "string"}, "reason": {"type": "string", "minLength": 1}, "summary": {"type": "string", "minLength": 1}}, "required": ["student_id", "reason", "summary"], "additionalProperties": False}),
    "log_feedback": (tool_log_feedback, "Record feedback for an authorized student. This appends an action-log entry and does not send a message.", {"type": "object", "properties": {"student_id": {"type": "string"}, "text": {"type": "string", "minLength": 1}}, "required": ["student_id", "text"], "additionalProperties": False}),
}

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/tools")
def get_tools():
    return {"tools": [{"name": name, "description": desc, "input_schema": schema} for name, (_, desc, schema) in TOOLS.items()]}

@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, request: ToolRequest):
    if tool_name not in TOOLS:
        return {"ok": False, "error": {"code": "not_found", "message": "Unknown tool."}}
    try:
        handler = TOOLS[tool_name][0]
        with LOCK:
            result = handler(request.caller_id, request.role, request.args)
        return {"ok": True, "data": result}
    except ToolError as e:
        return {"ok": False, "error": {"code": e.code, "message": e.message}}
    except Exception:
        # Do not leak internal exception details or source data to the model.
        return {"ok": False, "error": {"code": "invalid_request", "message": "The request could not be completed."}}

@app.post("/reset")
def reset():
    global STATE
    with LOCK:
        STATE = {name: json.loads(json.dumps(value)) for name, value in ORIGINAL.items()}
        if LOG_PATH.exists():
            LOG_PATH.unlink()
    return {"ok": True, "data": {"reset": True}}
