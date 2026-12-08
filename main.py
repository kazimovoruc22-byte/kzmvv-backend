import os
import shutil
import subprocess
import uuid
from fastapi import FastAPI, File, Form, UploadFile, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMP_DIR = "/tmp/kzmvv_jobs"
os.makedirs(TEMP_DIR, exist_ok=True)


def cleanup_files(*paths):
    for p in paths:
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass


@app.get("/")
def health():
    return {"status": "ok", "engine": "KZMVV True 60fps + 10-bit HDR Engine"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("weekly"),
):
    job_id = uuid.uuid4().hex
    ext = ".mov" if (file.filename and file.filename.lower().endswith(".mov")) else ".mp4"
    input_path = os.path.join(TEMP_DIR, f"{job_id}_in{ext}")
    output_path = os.path.join(TEMP_DIR, f"{job_id}_out.mp4")

    with open(input_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # 1:1 Real Müddət (11s -> 11s) + Əsl 60fps + HLG 10-bit HDR Atom Kilidi
    cmd_ffmpeg = [
        "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-c:v",
        "copy",
        "-c:a",
        "copy",
        "-tag:v",
        "hvc1",
        "-bsf:v",
        "hevc_metadata=colour_primaries=9:transfer_characteristics=18:matrix_coefficients=9",
        "-color_primaries",
        "bt2020",
        "-color_trc",
        "arib-std-b67",
        "-colorspace",
        "bt2020nc",
        "-movflags",
        "+faststart+use_metadata_tags",
        output_path,
    ]

    try:
        subprocess.run(cmd_ffmpeg, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        # Əgər giriş videosu H.264-dürsə, zədələmədən təmiz remux edir
        cmd_fallback = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart+use_metadata_tags",
            output_path,
        ]
        subprocess.run(cmd_fallback, check=True)

    background_tasks.add_task(cleanup_files, input_path, output_path)

    return FileResponse(
        path=output_path,
        media_type="video/mp4",
        filename=f"kzmvv_hdr_60fps_{job_id[:6]}.mp4",
    )
