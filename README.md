# Alcovia Assistant Tool Layer

A FastAPI service exposing eight model-callable tools over the supplied Alcovia JSON dataset.

## Run locally

```bash
python -m venv .venv
# Windows PowerShell:
.venv\\Scripts\\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
python run.py
```

Open `http://127.0.0.1:8000/docs` for Swagger UI.

Run automated tests:

```bash
pytest -q
```

## API

- `GET /health` — health check.
- `GET /tools` — tool descriptions and JSON argument schemas.
- `POST /tools/{tool_name}` — execute one of the eight tools. Request body:

```json
{
  "caller_id": "ST001",
  "role": "teen",
  "args": {"student_id": "ST001"}
}
```

- `POST /reset` — restore the original JSON datasets and clear the action log.

## Available tools

1. `list_students`
2. `get_roadmap`
3. `list_sessions`
4. `get_progress`
5. `search_faqs`
6. `reschedule_session`
7. `escalate_to_coach`
8. `log_feedback`

## Design and safety decisions

- `meta.json` is the reference clock; business rules do not depend on the machine's current time.
- Student-specific access is checked centrally: teens can access themselves, parents only linked students, and coaches only assigned students.
- Session output is allow-listed. Internal mentor notes are never returned to teens or parents.
- Progress dates in `YYYY-MM-DD` and `DD/MM/YYYY` are normalized to `YYYY-MM-DD`; unparseable dates are omitted.
- Internal-only FAQs are restricted to coaches. Search ranking favors question matches and newer FAQ updates.
- Rescheduling enforces the latest supplied policy: at least 12 hours' notice, no more than three reschedules per student per calendar month, and a future timezone-aware target.
- A rescheduled session is written to `data/sessions.json` using an atomic file replacement, so it survives process restarts.
- Escalations and feedback are durably recorded as JSON Lines audit/action records in `actions_log.jsonl`. These are action records, not a separate task-management or feedback database; the tools do not send messages.
- An immutable baseline is kept under `data/_original/`; `/reset` restores those baseline JSON files even after the service has restarted, then removes the action log.

## Testing notes

The automated test suite covers the sample calls, role-based authorization, linked-parent access, coach scope, internal-note filtering, FAQ audience restrictions, date normalization, missing roadmaps, rescheduling rules, persistence to disk, action logging, reset behavior, and reset-after-restart behavior.

Manual Swagger checks can supplement the automated suite. Record only results actually observed in your local environment.

## Production considerations

The assignment request carries `caller_id` and `role` in the request body. In a production deployment, these values must come from verified authentication middleware rather than being trusted from an arbitrary client. JSON files and a local action log are suitable for this take-home service, not a concurrent multi-instance production system.
