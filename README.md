# DataLab — Setup & Deployment Guide

## What you have

```
datalab-backend/
  main.py           ← FastAPI backend (all API logic)
  requirements.txt  ← Python dependencies
  render.yaml       ← One-click Render deploy config

datalab-starter/
  index.html        ← Complete frontend (upload, charts, image lab, export)
```

---

## Running locally (test on your own machine first)

### 1. Backend

You need Python 3.10 or newer.

```bash
cd datalab-backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

The API is now running at http://localhost:8000
You can view auto-generated API docs at http://localhost:8000/docs

### 2. Frontend

Just open the HTML file in your browser:

```bash
open datalab-starter/index.html
# or on Windows: start datalab-starter/index.html
```

The frontend auto-detects localhost and points to http://localhost:8000.
Upload a CSV file and click Process — it will call the real backend.

---

## Deploying to Render (free hosting)

Render is free for this type of project and supports Python.

### Step 1 — Push to GitHub

Create a new GitHub repository and push the `datalab-backend` folder:

```bash
git init
git add .
git commit -m "Initial DataLab backend"
git remote add origin https://github.com/YOUR_USERNAME/datalab-backend.git
git push -u origin main
```

### Step 2 — Deploy on Render

1. Go to https://render.com and sign up (free, no card needed)
2. Click "New +" → "Web Service"
3. Connect your GitHub account and select your repo
4. Render will detect `render.yaml` automatically
5. Click "Create Web Service"
6. Wait ~2 minutes for the first deploy

Your backend will be live at something like:
`https://datalab-api-xxxx.onrender.com`

### Step 3 — Update the frontend URL

Open `index.html` and find this line near the top of the script section:

```javascript
const API = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1'
  ? 'http://localhost:8000'
  : '';
```

Change the empty string `''` to your Render URL:

```javascript
  : 'https://datalab-api-xxxx.onrender.com'
```

### Step 4 — Host the frontend

Option A — Serve it from the backend (simplest):
Copy `index.html` into the `datalab-backend` folder, then add this to `main.py`
just before the last line:

```python
app.mount("/", StaticFiles(directory=".", html=True), name="static")
```

Then redeploy. Visit your Render URL directly — no separate frontend hosting needed.

Option B — Use Netlify (also free):
1. Go to https://netlify.com
2. Drag and drop the `datalab-starter` folder onto the Netlify dashboard
3. Done — you get a free URL like `https://datalab-yourname.netlify.app`

---

## API endpoints reference

| Method | Endpoint | What it does |
|--------|----------|--------------|
| POST | /api/upload | Upload files, returns session ID + full summary |
| GET  | /api/session/{id} | Get session metadata |
| GET  | /api/data/{id} | Get chart-ready time series data |
| GET  | /api/anomalies/{id} | Get list of statistical outliers |
| GET  | /api/images/{id} | List uploaded images for a session |
| GET  | /api/image/{id}/{filename} | Serve a specific image |
| GET  | /api/export/csv/{id} | Download processed CSV summary |
| POST | /api/report/{id} | Start report generation job |
| GET  | /api/report/status/{id} | Check if report is ready |
| GET  | /api/report/download/{id} | Download the finished report |

---

## Notes on the free Render tier

- The server sleeps after 15 minutes of no traffic
- First request after sleep takes ~30 seconds to wake up
- 512 MB RAM — fine for datasets up to ~50 MB
- For very large files (100 MB+) you would need a paid tier or chunked uploads

## Upgrading later

When the project grows, the main things to add are:
- A real database (PostgreSQL on Render is free up to 1 GB)
- Redis for background job queuing (Celery) on large files
- PDF report generation via `reportlab` (add to requirements.txt)
- User accounts and saved sessions
