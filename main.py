"""
DataLab Backend — FastAPI
Handles file upload, validation, data processing, and report generation.
"""

import os, io, uuid, json, time, math
from pathlib import Path
from datetime import datetime
from typing import Optional

import pandas as pd
import numpy as np
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ── App setup ──────────────────────────────────────────────────────────────
app = FastAPI(title="DataLab API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # tighten this to your frontend URL in production
    allow_methods=["*"],
    allow_headers=["*"],
)

# Simple in-memory session store (replace with Redis or a DB for production)
SESSIONS: dict[str, dict] = {}

UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

REPORT_DIR = Path("reports")
REPORT_DIR.mkdir(exist_ok=True)


# ── Helpers ────────────────────────────────────────────────────────────────

SUPPORTED_DATA_EXTS  = {".csv", ".tsv", ".xlsx", ".xls", ".json", ".txt"}
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp"}
MAX_FILE_BYTES       = 200 * 1024 * 1024   # 200 MB

def make_session_id() -> str:
    return str(uuid.uuid4())[:8].upper()

def detect_timestamp_col(df: pd.DataFrame) -> Optional[str]:
    """Return the name of the most likely timestamp column, or None."""
    for col in df.columns:
        lower = col.lower()
        if any(k in lower for k in ("time", "date", "ts", "timestamp", "datetime")):
            return col
    # fallback: try to parse each column
    for col in df.columns:
        try:
            pd.to_datetime(df[col].dropna().head(5))
            return col
        except Exception:
            pass
    return None

def detect_sensor_columns(df: pd.DataFrame, ts_col: Optional[str]) -> list[str]:
    """Return all numeric columns that aren't the timestamp column."""
    numeric = df.select_dtypes(include=[np.number]).columns.tolist()
    if ts_col and ts_col in numeric:
        numeric.remove(ts_col)
    return numeric

def compute_stats(series: pd.Series) -> dict:
    clean = series.dropna()
    if len(clean) == 0:
        return {"min": None, "max": None, "mean": None, "std": None,
                "missing": len(series), "anomalies": 0}
    z = np.abs((clean - clean.mean()) / (clean.std() + 1e-9))
    anomalies = int((z > 3).sum())
    return {
        "min":       round(float(clean.min()), 6),
        "max":       round(float(clean.max()), 6),
        "mean":      round(float(clean.mean()), 6),
        "std":       round(float(clean.std()), 6),
        "missing":   int(series.isna().sum()),
        "anomalies": anomalies,
    }

def parse_dataframe(path: Path, ext: str) -> pd.DataFrame:
    if ext == ".csv":
        return pd.read_csv(path)
    elif ext == ".tsv":
        return pd.read_csv(path, sep="\t")
    elif ext in (".xlsx", ".xls"):
        return pd.read_excel(path)
    elif ext == ".json":
        return pd.read_json(path)
    elif ext == ".txt":
        # try comma, then tab, then whitespace
        for sep in (",", "\t", r"\s+"):
            try:
                df = pd.read_csv(path, sep=sep, engine="python")
                if len(df.columns) > 1:
                    return df
            except Exception:
                pass
        raise ValueError("Could not parse TXT file — check delimiter")
    raise ValueError(f"Unsupported extension: {ext}")


# ── Routes ─────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {"status": "DataLab API running"}


@app.post("/api/upload")
async def upload_files(files: list[UploadFile] = File(...)):
    """
    Accept one or more files. Parse data files immediately.
    Returns a session ID and a summary for each file.
    """
    session_id   = make_session_id()
    session_dir  = UPLOAD_DIR / session_id
    session_dir.mkdir(exist_ok=True)

    results      = []
    all_sensors  = []
    total_rows   = 0
    image_files  = []
    data_files   = []
    time_ranges  = []

    for upload in files:
        filename = upload.filename or "unnamed"
        ext = Path(filename).suffix.lower()
        size = 0

        # Save file to disk
        dest = session_dir / filename
        content = await upload.read()
        size = len(content)

        if size > MAX_FILE_BYTES:
            results.append({"filename": filename, "status": "error",
                             "message": f"File too large ({size/1e6:.1f} MB, max 200 MB)"})
            continue

        dest.write_bytes(content)

        # ── Image file ──
        if ext in SUPPORTED_IMAGE_EXTS:
            image_files.append(filename)
            results.append({
                "filename": filename,
                "type":     "image",
                "size_kb":  round(size / 1024, 1),
                "status":   "ok",
            })
            continue

        # ── Data file ──
        if ext not in SUPPORTED_DATA_EXTS:
            results.append({"filename": filename, "status": "error",
                             "message": f"Unsupported format: {ext}"})
            continue

        try:
            df = parse_dataframe(dest, ext)
        except Exception as e:
            results.append({"filename": filename, "status": "error", "message": str(e)})
            continue

        ts_col      = detect_timestamp_col(df)
        sensor_cols = detect_sensor_columns(df, ts_col)
        nrows       = len(df)
        total_rows += nrows

        # Time range
        time_range = None
        if ts_col:
            try:
                ts = pd.to_datetime(df[ts_col], errors="coerce").dropna()
                if len(ts):
                    duration_h = (ts.max() - ts.min()).total_seconds() / 3600
                    time_range = {
                        "start":      str(ts.min()),
                        "end":        str(ts.max()),
                        "duration_h": round(duration_h, 2),
                    }
                    time_ranges.append(duration_h)
            except Exception:
                pass

        # Per-sensor stats
        sensors = []
        total_anomalies = 0
        for col in sensor_cols:
            stats = compute_stats(df[col])
            total_anomalies += stats["anomalies"]
            sensors.append({"name": col, **stats})
        all_sensors.extend(sensors)

        data_files.append(filename)
        results.append({
            "filename":        filename,
            "type":            "data",
            "size_kb":         round(size / 1024, 1),
            "rows":            nrows,
            "columns":         list(df.columns),
            "sensor_columns":  sensor_cols,
            "timestamp_col":   ts_col,
            "time_range":      time_range,
            "sensors":         sensors,
            "total_anomalies": total_anomalies,
            "status":          "ok",
        })

    # Build validation messages
    validation = build_validation(results, data_files, image_files)

    # Store session
    SESSIONS[session_id] = {
        "created":     datetime.now().isoformat(),
        "session_dir": str(session_dir),
        "files":       results,
        "data_files":  data_files,
        "image_files": image_files,
    }

    summary = {
        "session_id":    session_id,
        "total_rows":    total_rows,
        "total_sensors": len(all_sensors),
        "total_images":  len(image_files),
        "duration_h":    round(max(time_ranges), 2) if time_ranges else None,
        "total_anomalies": sum(s.get("anomalies", 0) for s in all_sensors),
        "sensors":       all_sensors,
        "validation":    validation,
        "files":         results,
    }

    return JSONResponse(summary)


def build_validation(results, data_files, image_files) -> list[dict]:
    msgs = []
    ok_data = [r for r in results if r.get("type") == "data" and r.get("status") == "ok"]
    err     = [r for r in results if r.get("status") == "error"]

    if ok_data:
        msgs.append({"level": "ok",   "msg": "File format recognised",
                     "detail": f"{len(ok_data)} data file(s), {len(image_files)} image(s) loaded"})
    if err:
        for e in err:
            msgs.append({"level": "error", "msg": f"Could not parse {e['filename']}",
                         "detail": e.get("message", "Unknown error")})

    ts_found = [r for r in ok_data if r.get("timestamp_col")]
    if ts_found:
        msgs.append({"level": "ok",  "msg": "Timestamps detected",
                     "detail": f"Found in: {', '.join(r['filename'] for r in ts_found)}"})
    elif ok_data:
        msgs.append({"level": "warn", "msg": "No timestamp column detected",
                     "detail": "Time-series charts may not be available"})

    missing_total = sum(
        s.get("missing", 0)
        for r in ok_data
        for s in r.get("sensors", [])
    )
    if missing_total == 0:
        msgs.append({"level": "ok",   "msg": "No missing values", "detail": "All sensor columns fully populated"})
    else:
        msgs.append({"level": "warn", "msg": f"{missing_total} missing values detected",
                     "detail": "Rows with nulls will be skipped in calculations"})

    anom_total = sum(r.get("total_anomalies", 0) for r in ok_data)
    if anom_total:
        msgs.append({"level": "warn", "msg": f"{anom_total} statistical anomalies",
                     "detail": "Values more than 3 standard deviations from the mean"})
    else:
        msgs.append({"level": "ok",   "msg": "No outliers detected", "detail": "All values within 3σ"})

    big = [r for r in ok_data if r.get("size_kb", 0) > 10_000]
    if big:
        msgs.append({"level": "warn", "msg": "Large file(s) detected",
                     "detail": f"{big[0]['filename']} — processing may take a moment"})

    if image_files:
        msgs.append({"level": "ok",  "msg": f"{len(image_files)} images indexed",
                     "detail": "Available in the image comparison lab"})

    return msgs


@app.get("/api/session/{session_id}")
def get_session(session_id: str):
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    return SESSIONS[session_id]


@app.get("/api/data/{session_id}")
def get_chart_data(
    session_id: str,
    sensors: Optional[str] = None,    # comma-separated sensor names
    max_points: int = 500,             # downsample to this many points per sensor
):
    """Return time-series data ready for chart rendering."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")

    session     = SESSIONS[session_id]
    session_dir = Path(session["session_dir"])
    output      = {}

    for fname in session["data_files"]:
        path = session_dir / fname
        ext  = path.suffix.lower()
        try:
            df = parse_dataframe(path, ext)
        except Exception:
            continue

        ts_col      = detect_timestamp_col(df)
        sensor_cols = detect_sensor_columns(df, ts_col)

        # Filter to requested sensors
        if sensors:
            wanted = [s.strip() for s in sensors.split(",")]
            sensor_cols = [c for c in sensor_cols if c in wanted]

        # Build time axis
        if ts_col:
            try:
                df["_ts"] = pd.to_datetime(df[ts_col], errors="coerce")
                df = df.sort_values("_ts").dropna(subset=["_ts"])
                t_axis = df["_ts"].dt.strftime("%Y-%m-%dT%H:%M:%S").tolist()
            except Exception:
                t_axis = list(range(len(df)))
        else:
            t_axis = list(range(len(df)))

        # Downsample if needed
        step = max(1, math.ceil(len(df) / max_points))
        df_s = df.iloc[::step]
        t_s  = t_axis[::step]

        for col in sensor_cols:
            vals = df_s[col].round(6).tolist()
            output[col] = {"timestamps": t_s, "values": vals, "source_file": fname}

    return JSONResponse({"series": output, "session_id": session_id})


@app.get("/api/anomalies/{session_id}")
def get_anomalies(session_id: str):
    """Return rows that are statistical outliers (|z| > 3) for any sensor."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")

    session     = SESSIONS[session_id]
    session_dir = Path(session["session_dir"])
    anomaly_list = []

    for fname in session["data_files"]:
        path = session_dir / fname
        ext  = path.suffix.lower()
        try:
            df = parse_dataframe(path, ext)
        except Exception:
            continue

        ts_col      = detect_timestamp_col(df)
        sensor_cols = detect_sensor_columns(df, ts_col)

        for col in sensor_cols:
            series = df[col].dropna()
            if len(series) < 5:
                continue
            z = np.abs((series - series.mean()) / (series.std() + 1e-9))
            outlier_idx = z[z > 3].index
            for idx in outlier_idx[:20]:   # cap at 20 per sensor
                row = {
                    "sensor":    col,
                    "row_index": int(idx),
                    "value":     round(float(df.loc[idx, col]), 6),
                    "z_score":   round(float(z[idx]), 2),
                    "file":      fname,
                }
                if ts_col and idx in df.index:
                    row["timestamp"] = str(df.loc[idx, ts_col])
                anomaly_list.append(row)

    anomaly_list.sort(key=lambda x: x["z_score"], reverse=True)
    return JSONResponse({"anomalies": anomaly_list[:100], "total": len(anomaly_list)})


@app.get("/api/images/{session_id}")
def list_images(session_id: str):
    """Return metadata for all images in the session."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    session     = SESSIONS[session_id]
    session_dir = Path(session["session_dir"])
    images      = []
    for fname in session.get("image_files", []):
        path = session_dir / fname
        if path.exists():
            images.append({
                "filename": fname,
                "size_kb":  round(path.stat().st_size / 1024, 1),
                "url":      f"/api/image/{session_id}/{fname}",
            })
    return JSONResponse({"images": images})


@app.get("/api/image/{session_id}/{filename}")
def serve_image(session_id: str, filename: str):
    """Serve a single uploaded image."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    session_dir = Path(SESSIONS[session_id]["session_dir"])
    path = session_dir / filename
    if not path.exists():
        raise HTTPException(404, "Image not found")
    return FileResponse(path)


@app.get("/api/export/csv/{session_id}")
def export_csv(session_id: str):
    """Export a processed summary CSV with per-sensor stats."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")

    session     = SESSIONS[session_id]
    session_dir = Path(session["session_dir"])
    rows        = []

    for finfo in session["files"]:
        if finfo.get("type") != "data" or finfo.get("status") != "ok":
            continue
        fname = finfo["filename"]
        for s in finfo.get("sensors", []):
            rows.append({
                "file":      fname,
                "sensor":    s["name"],
                "min":       s["min"],
                "max":       s["max"],
                "mean":      s["mean"],
                "std":       s["std"],
                "missing":   s["missing"],
                "anomalies": s["anomalies"],
            })

    if not rows:
        raise HTTPException(404, "No sensor data to export")

    df  = pd.DataFrame(rows)
    out = REPORT_DIR / f"summary_{session_id}.csv"
    df.to_csv(out, index=False)
    return FileResponse(out, filename=f"datalab_summary_{session_id}.csv",
                        media_type="text/csv")


@app.post("/api/report/{session_id}")
async def generate_report(session_id: str, background_tasks: BackgroundTasks):
    """Kick off a report generation job."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    job_id = str(uuid.uuid4())[:8]
    SESSIONS[session_id]["report_job"] = {"id": job_id, "status": "running"}
    background_tasks.add_task(build_report, session_id, job_id)
    return {"job_id": job_id, "status": "running"}


@app.get("/api/report/status/{session_id}")
def report_status(session_id: str):
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    job = SESSIONS[session_id].get("report_job")
    if not job:
        return {"status": "not_started"}
    return job


@app.get("/api/report/download/{session_id}")
def download_report(session_id: str):
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    job = SESSIONS[session_id].get("report_job", {})
    if job.get("status") != "done":
        raise HTTPException(400, "Report not ready yet")
    path = Path(job["path"])
    if not path.exists():
        raise HTTPException(404, "Report file missing")
    return FileResponse(path, filename=f"datalab_report_{session_id}.txt",
                        media_type="text/plain")


def build_report(session_id: str, job_id: str):
    """Build a plain-text research report (extend to PDF with reportlab later)."""
    try:
        session     = SESSIONS[session_id]
        session_dir = Path(session["session_dir"])
        lines       = []
        lines.append("=" * 60)
        lines.append("DATALAB — EXPERIMENT ANALYSIS REPORT")
        lines.append(f"Session: {session_id}")
        lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append("=" * 60)
        lines.append("")

        # File overview
        lines.append("FILES UPLOADED")
        lines.append("-" * 40)
        for f in session["files"]:
            t = f.get("type", "unknown")
            status = f.get("status", "?")
            lines.append(f"  {f['filename']}  [{t}]  {f.get('size_kb', '?')} KB  — {status}")
            if t == "data" and status == "ok":
                lines.append(f"    Rows: {f.get('rows','?')}   Sensors: {len(f.get('sensors',[]))}")
                if f.get("time_range"):
                    tr = f["time_range"]
                    lines.append(f"    Time range: {tr['start']} → {tr['end']}  ({tr['duration_h']} h)")
        lines.append("")

        # Sensor stats
        lines.append("SENSOR STATISTICS")
        lines.append("-" * 40)
        lines.append(f"  {'Sensor':<28} {'Min':>10} {'Max':>10} {'Mean':>10} {'Std':>10} {'Missing':>8} {'Anomalies':>10}")
        lines.append("  " + "-" * 86)
        for f in session["files"]:
            if f.get("type") != "data" or f.get("status") != "ok":
                continue
            for s in f.get("sensors", []):
                lines.append(
                    f"  {s['name']:<28} {str(s['min']):>10} {str(s['max']):>10} "
                    f"{str(s['mean']):>10} {str(s['std']):>10} "
                    f"{str(s['missing']):>8} {str(s['anomalies']):>10}"
                )
        lines.append("")

        # Anomalies from all sensors
        total_anom = sum(
            s.get("anomalies", 0)
            for f in session["files"]
            if f.get("type") == "data"
            for s in f.get("sensors", [])
        )
        lines.append("ANOMALY SUMMARY")
        lines.append("-" * 40)
        lines.append(f"  Total statistical outliers (|z| > 3): {total_anom}")
        lines.append("  Run GET /api/anomalies/{session_id} for full row-level detail.")
        lines.append("")

        # Images
        if session.get("image_files"):
            lines.append("IMAGES")
            lines.append("-" * 40)
            for img in session["image_files"]:
                lines.append(f"  {img}")
            lines.append("")

        lines.append("=" * 60)
        lines.append("END OF REPORT")

        out = REPORT_DIR / f"report_{session_id}.txt"
        out.write_text("\n".join(lines))

        SESSIONS[session_id]["report_job"].update({"status": "done", "path": str(out)})
    except Exception as e:
        SESSIONS[session_id]["report_job"].update({"status": "error", "message": str(e)})
