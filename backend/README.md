# FastAPI Backend

## Setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
uvicorn app.main:app --reload --port 8000
```

## Endpoints

- `GET /health`
- `POST /upload` with multipart form field `file`
