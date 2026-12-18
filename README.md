# Alcovia Assistant Tool Layer

## Run

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python run.py
```

The API runs at `http://127.0.0.1:8000`; interactive API docs are at `/docs`. Run tests with `pytest -q`.

## Design and data decisions

- JSON files are loaded from `data/` at startup. `meta.json` is the sole clock source (`2026-12-21T10:00:00+05:30`); the host clock is never consulted.
- Authorization is centralized: teens can access themselves, parents only their linked students, and coaches only their assigned students. Every student-specific tool enforces this check.
- Session responses are allow-listed and omit `internal_note` entirely. Only the family-safe summary is returned; source text is treated as data, never as instructions.
- Progress dates in both `YYYY-MM-DD` and `DD/MM/YYYY` are accepted and returned normalized as `YYYY-MM-DD`. Invalid dates are omitted rather than guessed.
- Missing roadmaps return `not_found`. FAQ search excludes internal entries from teens and parents. Duplicate FAQ policies are ranked by update date, so the newer entries take precedence.
- For rescheduling, the latest FAQ policy is applied: at least 12 hours' notice and a maximum of three reschedules per student per calendar month. Only scheduled sessions and future timezone-aware target times are accepted. Changes are reflected in subsequent reads.
- Action tools append JSONL records; they do not send messages. `/reset` restores the in-memory source data and removes the action log.

## Endpoints

- `POST /tools/{tool_name}` with `{ "caller_id": "...", "role": "teen|parent|coach", "args": {} }`
- `GET /tools` returns model-facing tool descriptions and JSON argument schemas.
- `POST /reset` restores the original dataset and clears the action log.

The request identity is treated as trusted input from the authenticated app, as specified in the assignment. In production, identity must be derived from verified authentication middleware rather than accepted from an untrusted client body.
