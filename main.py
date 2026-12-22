import os
import json
import uuid
import shutil
import secrets
import logging
import subprocess
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import FastAPI, File, Form, UploadFile, BackgroundTasks, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

logger = logging.getLogger("kzmvv")
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="KZMVV Method - Secure Remux & License Engine")

raw_origins = os.getenv("ALLOWED_ORIGINS", "*")
allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
allow_credentials = False if allowed_origins == ["*"] else True

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=allow_credentials,
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
)

WORK_DIR = "/tmp/kzmvv_jobs"
os.makedirs(WORK_DIR, exist_ok=True)

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "60"))
MAX_DURATION_SEC = float(os.getenv("MAX_DURATION_SEC", "45"))
CMD_TIMEOUT_SEC = int(os.getenv("CMD_TIMEOUT_SEC", "90"))

TIER_RANK = {"standard": 1, "weekly": 2, "premium": 3}
MODE_MIN_RANK = {"standard": 1, "weekly": 2, "premium": 3}


def cleanup_job(job_dir: str):
    try:
        if os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)
    except Exception:
        pass


def run_cmd(cmd: list[str], timeout: int = CMD_TIMEOUT_SEC) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
        timeout=timeout,
    )


def supabase_headers() -> dict:
    return {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def supabase_configured() -> bool:
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def fetch_code_record(code: str) -> dict | None:
    url = f"{SUPABASE_URL}/rest/v1/activation_codes"
    params = {"code": f"eq.{code}", "select": "*", "limit": "1"}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, headers=supabase_headers(), params=params)
        r.raise_for_status()
        rows = r.json()
        return rows[0] if isinstance(rows, list) and rows else None


async def verify_and_activate_code(code: str, device_id: str) -> tuple[bool, str, dict | None]:
    code = (code or "").strip().upper()
    device_id = (device_id or "").strip()
    if not code or len(device_id) < 6:
        return False, "Kod və ya cihaz identifikatoru yanlışdır.", None

    if not supabase_configured():
        return False, "Serverdə Supabase lisenziya bazası konfiqurasiya olunmayıb.", None

    row = await fetch_code_record(code)
    if not row:
        return False, "Kod tapılmadı və ya yanlışdır.", None

    now = datetime.now(timezone.utc)
    tier = str(row.get("tier") or "standard")
    days = int(row.get("days") or 30)
    is_used = bool(row.get("is_used"))
    bound_device = row.get("device_id")
    expires_at = parse_iso_dt(row.get("expires_at"))

    if is_used:
        if bound_device != device_id:
            return False, "Bu kod başqa cihazda aktivləşdirilib.", None
        if not expires_at or now >= expires_at:
            return False, "Kodun müddəti bitib. Eyni kodu təkrar aktivləşdirmək olmaz.", None
        return True, "Aktiv", {
            "code": code,
            "tier": tier,
            "expires_at": expires_at.isoformat(),
        }

    new_expires = now + timedelta(days=days)
    url = f"{SUPABASE_URL}/rest/v1/activation_codes"
    params = {"code": f"eq.{code}", "is_used": "eq.false"}
    payload = {
        "is_used": True,
        "device_id": device_id,
        "used_at": now.isoformat(),
        "expires_at": new_expires.isoformat(),
    }
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.patch(url, headers=supabase_headers(), params=params, json=payload)
        r.raise_for_status()
        updated = r.json()

    if not updated:
        recheck = await fetch_code_record(code)
        exp = parse_iso_dt(recheck.get("expires_at")) if recheck else None
        if recheck and recheck.get("device_id") == device_id and exp and now < exp:
            return True, "Aktiv", {"code": code, "tier": recheck.get("tier", tier), "expires_at": exp.isoformat()}
        return False, "Kod artıq istifadə olunub.", None

    return True, "Aktivləşdirildi", {
        "code": code,
        "tier": tier,
        "expires_at": new_expires.isoformat(),
    }


def probe_video(path: str) -> dict:
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ]
    res = run_cmd(cmd, timeout=25)
    data = json.loads(res.stdout)
    video_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    audio_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width", 1080))
    height = int(video_stream.get("height", 1920))
    pix_fmt = video_stream.get("pix_fmt", "")
    color_transfer = video_stream.get("color_transfer", "")
    color_primaries = video_stream.get("color_primaries", "")
    codec_name = video_stream.get("codec_name", "")
    duration = float(data.get("format", {}).get("duration", 0.0) or 0.0)

    is_10bit = "10" in pix_fmt or "p10" in pix_fmt
    is_hdr = (
        color_transfer in ("smpte2084", "arib-std-b67")
        or color_primaries == "bt2020"
        or is_10bit
    )

    return {
        "width": width,
        "height": height,
        "codec_name": codec_name,
        "is_hdr": is_hdr,
        "has_audio": audio_stream is not None,
        "duration": duration,
    }


def patch_file(file_path: str) -> None:
    """Lavf və digər ffmpeg imzalarını təmizləyir + bəzi string-ləri dəyişir."""
    chunk_size = 1024 * 1024
    overlap = 64
    file_size = os.path.getsize(file_path)

    # Silinəcək / dəyişdiriləcək string-lər
    targets = [
        (b"Lavf", b"    "),
        (b"libavformat", b"           "),
        (b"Lavc", b"    "),
        (b"libavcodec", b"          "),
    ]

    with open(file_path, "r+b") as f:
        offset = 0
        while offset < file_size:
            f.seek(offset)
            buf = bytearray(f.read(chunk_size + overlap))
            if not buf:
                break
            changed = False
            for old, new in targets:
                idx = 0
                while True:
                    pos = buf.find(old, idx)
                    if pos == -1:
                        break
                    end = min(len(buf), pos + len(new))
                    for i in range(pos, end):
                        if i - pos < len(new):
                            buf[i] = new[i - pos]
                    changed = True
                    idx = pos + 4
            if changed:
                f.seek(offset)
                write_len = min(chunk_size, file_size - offset)
                f.write(buf[:write_len])
            offset += chunk_size


@app.api_route("/", methods=["GET", "HEAD"])
def health():
    return {
        "status": "ok",
        "max_upload_mb": MAX_UPLOAD_MB,
        "max_duration_sec": MAX_DURATION_SEC,
    }


@app.post("/activate")
async def activate_license(payload: dict):
    code = str(payload.get("code", "")).strip().upper()
    device_id = str(payload.get("device_id", "")).strip()
    try:
        ok, msg, info = await verify_and_activate_code(code, device_id)
        if not ok:
            return JSONResponse(status_code=403, content={"error": msg})
        return {"ok": True, "message": msg, **info}
    except httpx.HTTPStatusError as exc:
        logger.error("Supabase HTTP error during /activate: %s", exc.response.text[:300])
        return JSONResponse(status_code=500, content={"error": "Lisenziya bazası ilə əlaqədə xəta baş verdi."})
    except Exception:
        logger.exception("Unexpected error during /activate")
        return JSONResponse(status_code=500, content={"error": "Lisenziya yoxlanışı zamanı xəta baş verdi."})


@app.post("/admin/generate-code")
async def admin_generate_code(payload: dict, x_admin_token: str = Header(default="")):
    if not ADMIN_TOKEN or not secrets.compare_digest(x_admin_token, ADMIN_TOKEN):
        return JSONResponse(status_code=401, content={"error": "İcazə yoxdur."})
    if not supabase_configured():
        return JSONResponse(status_code=500, content={"error": "Supabase konfiqurasiya olunmayıb."})

    plan = str(payload.get("plan", "P30")).upper()
    mapping = {
        "S30": ("standard", 30),
        "W07": ("weekly", 7),
        "P30": ("premium", 30),
    }
    if plan not in mapping:
        return JSONResponse(status_code=400, content={"error": "Yanlış paket seçimi."})

    tier, days = mapping[plan]
    rand_part = secrets.token_hex(2).upper() + str(secrets.randbelow(89) + 10)
    full_code = f"KZM-{plan}-{rand_part}"

    url = f"{SUPABASE_URL}/rest/v1/activation_codes"
    record = {"code": full_code, "tier": tier, "days": days, "is_used": False}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, headers=supabase_headers(), json=record)
        r.raise_for_status()

    return {"ok": True, "code": full_code, "tier": tier, "days": days}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("premium"),
    code: str = Form(...),
    device_id: str = Form(...),
):
    if mode not in MODE_MIN_RANK:
        return JSONResponse(status_code=400, content={"error": "Yanlış rejim seçilib."})

    try:
        ok, msg, lic = await verify_and_activate_code(code, device_id)
        if not ok:
            return JSONResponse(status_code=403, content={"error": msg})
    except Exception:
        logger.exception("License check failed during /optimize")
        return JSONResponse(status_code=500, content={"error": "Lisenziya yoxlanışı uğursuz oldu."})

    if TIER_RANK.get(lic["tier"], 0) < MODE_MIN_RANK[mode]:
        return JSONResponse(
            status_code=403,
            content={"error": "Aktiv paketiniz bu rejimi dəstəkləmir."},
        )

    job_id = uuid.uuid4().hex[:8]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1].lower()
    if ext not in (".mp4", ".mov", ".m4v"):
        ext = ".mp4"

    input_path = os.path.join(job_dir, f"in{ext}")
    out_filename = f"kzmvv_{mode}_{job_id}.mp4"
    final_path = os.path.join(job_dir, out_filename)

    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    written = 0

    try:
        with open(input_path, "wb") as out_f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    cleanup_job(job_dir)
                    return JSONResponse(
                        status_code=413,
                        content={"error": f"Fayl həddi aşıldı! Maksimum {MAX_UPLOAD_MB} MB yüklənə bilər."},
                    )
                out_f.write(chunk)

        info = probe_video(input_path)

        if info["duration"] > MAX_DURATION_SEC:
            cleanup_job(job_dir)
            return JSONResponse(
                status_code=400,
                content={"error": f"Video çox uzundur! Maksimum {int(MAX_DURATION_SEC)} saniyə dəstəklənir."},
            )

        if mode == "standard" and max(info["width"], info["height"]) >= 2160:
            cleanup_job(job_dir)
            return JSONResponse(
                status_code=400,
                content={"error": "Bu video 4K-dır! Standard (1080p) rejimdə emal olunmur."},
            )

        # ——— TikHaze üslubu: QuickTime + Audio birinci ———
        cmd = [
            "ffmpeg", "-y",
            "-i", input_path,
        ]

        # Audio birinci (ən vacib hiylə)
        if info["has_audio"]:
            cmd += ["-map", "0:a:0", "-map", "0:v:0"]
        else:
            cmd += ["-map", "0:v:0"]

        cmd += ["-c", "copy"]

        if info["codec_name"] == "hevc":
            cmd += ["-tag:v", "hvc1"]
        elif info["codec_name"] == "h264":
            cmd += ["-tag:v", "avc1"]

        if info["is_hdr"]:
            cmd += [
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-color_range", "tv",
            ]

        cmd += [
            "-map_metadata", "-1",
            "-map_chapters", "-1",
            "-metadata", "handler_name=Core Media Video",
            "-metadata:s:v:0", "handler_name=Core Media Video",
            "-metadata:s:a:0", "handler_name=Core Media Audio",
            "-video_track_timescale", "60000",
            "-fflags", "+bitexact",
            "-flags:v", "+bitexact",
            "-flags:a", "+bitexact",
            "-brand", "qt  ",
            "-movflags", "+faststart",
            "-f", "mov",
            final_path,
        ]

        run_cmd(cmd)
        patch_file(final_path)

        background_tasks.add_task(cleanup_job, job_dir)
        return FileResponse(
            path=final_path,
            media_type="video/mp4",
            filename=out_filename,
        )

    except subprocess.TimeoutExpired:
        cleanup_job(job_dir)
        return JSONResponse(status_code=504, content={"error": "Emal vaxtı bitdi. Daha qısa video sınayın."})
    except subprocess.CalledProcessError as e:
        cleanup_job(job_dir)
        logger.error("ffmpeg error: %s", e.stderr[:500] if e.stderr else "")
        return JSONResponse(status_code=500, content={"error": "Video konteynerinin emalında xəta baş verdi."})
    except Exception:
        cleanup_job(job_dir)
        logger.exception("Unexpected error during /optimize")
        return JSONResponse(status_code=500, content={"error": "Daxili server xətası baş verdi."})
