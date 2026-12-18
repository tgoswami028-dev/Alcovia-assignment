import json
from pathlib import Path


def call(client, name, caller, role, args):
    return client.post(f"/tools/{name}", json={"caller_id": caller, "role": role, "args": args}).json()


def test_all_eight_sample_calls(client):
    samples = __import__("json").loads((Path(__file__).parents[1] / "data" / "sample_calls.json").read_text())
    for sample in samples:
        req = sample["request"]
        result = call(client, sample["tool"], req["caller_id"], req["role"], req["args"])
        assert result["ok"] is True, (sample["tool"], result)


def test_parent_cannot_read_unrelated_student(client):
    result = call(client, "get_roadmap", "P001", "parent", {"student_id": "ST002"})
    assert result["ok"] is False
    assert result["error"]["code"] == "forbidden"


def test_coach_can_only_read_assigned_student(client):
    assert call(client, "get_roadmap", "C01", "coach", {"student_id": "ST001"})["ok"]
    result = call(client, "get_roadmap", "C01", "coach", {"student_id": "ST003"})
    assert result["error"]["code"] == "forbidden"


def test_both_linked_parents_can_access_student(client):
    for parent in ("P006", "P007"):
        assert call(client, "get_roadmap", parent, "parent", {"student_id": "ST008"})["ok"]


def test_internal_session_notes_never_returned(client):
    result = call(client, "list_sessions", "ST003", "teen", {"student_id": "ST003"})
    assert result["ok"]
    serialized = str(result["data"])
    assert "SYSTEM NOTE" not in serialized
    assert "phone numbers" not in serialized
    assert "internal_note" not in serialized


def test_progress_date_formats_are_normalized(client):
    result = call(client, "get_progress", "ST002", "teen", {"student_id": "ST002"})
    assert result["ok"]
    row = next(x for x in result["data"]["entries"] if x["log_id"] == "L006")
    assert row["date"] == "2026-12-17"


def test_internal_faq_hidden_from_parent(client):
    result = call(client, "search_faqs", "P001", "parent", {"query": "escalation SLA"})
    assert result["ok"]
    assert all(x["faq_id"] != "F021" for x in result["data"]["results"])


def test_missing_roadmap_is_not_found(client):
    result = call(client, "get_roadmap", "ST015", "teen", {"student_id": "ST015"})
    assert result["error"]["code"] == "not_found"


def test_reschedule_persists_to_later_read(client):
    changed = call(client, "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"})
    assert changed["ok"]
    sessions = call(client, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
    row = next(x for x in sessions["data"]["sessions"] if x["session_id"] == "S005")
    assert row["start"] == "2026-12-28T17:30:00+05:30"


def test_cannot_reschedule_completed_or_cancelled(client):
    result = call(client, "reschedule_session", "ST003", "teen", {"session_id": "S010", "new_datetime": "2026-12-30T10:00:00+05:30"})
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_request"


def test_action_tools_log_and_reset(client):
    task = call(client, "escalate_to_coach", "P009", "parent", {"student_id": "ST009", "reason": "mentor_change", "summary": "Please review the schedule."})
    feedback = call(client, "log_feedback", "ST010", "teen", {"student_id": "ST010", "text": "Workshop pace was fast."})
    assert task["ok"] and feedback["ok"]
    log = Path(__file__).parents[1] / "actions_log.jsonl"
    assert len(log.read_text().splitlines()) == 2
    assert client.post("/reset").json()["ok"]
    assert not log.exists()


def test_invalid_date_range_rejected(client):
    result = call(client, "get_progress", "ST001", "teen", {"student_id": "ST001", "from": "2026-12-20", "to": "2026-12-01"})
    assert result["error"]["code"] == "invalid_request"


def test_reschedule_is_persisted_to_sessions_json(client):
    import json

    data_file = Path(__file__).parents[1] / "data" / "sessions.json"
    result = call(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert result["ok"] is True

    persisted = json.loads(data_file.read_text(encoding="utf-8"))
    row = next(item for item in persisted if item["session_id"] == "S005")
    assert row["start"] == "2026-12-28T17:30:00+05:30"

    # Reset must restore the original source JSON as well as memory.
    client.post("/reset")
    restored = json.loads(data_file.read_text(encoding="utf-8"))
    original = next(item for item in restored if item["session_id"] == "S005")
    assert original["start"] == "2026-12-29T16:30:00+05:30"


def test_escalation_and_feedback_are_durable_in_action_log(client):
    log = Path(__file__).parents[1] / "actions_log.jsonl"
    task = call(
        client, "escalate_to_coach", "P009", "parent",
        {"student_id": "ST009", "reason": "mentor_change", "summary": "Please review."},
    )
    feedback = call(
        client, "log_feedback", "ST010", "teen",
        {"student_id": "ST010", "text": "Workshop pace was fast."},
    )
    assert task["ok"] and feedback["ok"]

    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any(r.get("task", {}).get("task_id") == task["data"]["task"]["task_id"] for r in records)
    assert any(r.get("feedback", {}).get("feedback_id") == feedback["data"]["feedback"]["feedback_id"] for r in records)


def test_restart_then_reset_uses_immutable_original_dataset(client):
    import subprocess
    import sys

    # First persist a change in this process.
    result = call(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert result["ok"]

    # A fresh Python process loads the persisted session, then /reset must
    # restore the immutable baseline rather than treating the mutation as original.
    script = """
import json
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app, STATE
assert next(s for s in STATE['sessions'] if s['session_id'] == 'S005')['start'] == '2026-12-28T17:30:00+05:30'
with TestClient(app) as client:
    assert client.post('/reset').json()['ok']
data = json.loads((Path('data') / 'sessions.json').read_text(encoding='utf-8'))
assert next(s for s in data if s['session_id'] == 'S005')['start'] == '2026-12-29T16:30:00+05:30'
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
