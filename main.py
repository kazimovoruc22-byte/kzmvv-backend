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
    return {"status": "ok", "engine": "KZMVV RTXFury + HDR Server Engine"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("weekly"),
):
    job_id = uuid.uuid4().hex
    ext = ".mov" if (file.filename and file.filename.lower().endswith(".mov")) else ".mp4"
    input_path = os.path.join(TEMP_DIR, f"{job_id}_in{ext}")
    step1_path = os.path.join(TEMP_DIR, f"{job_id}_step1.mp4")
    output_path = os.path.join(TEMP_DIR, f"{job_id}_out.mp4")

    with open(input_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    scale = "6" if mode == "premium" else "2"
    cmd_ffmpeg = [
        "ffmpeg",
        "-y",
        "-itsscale",
        scale,
        "-i",
        input_path,
        "-c:v",
        "copy",
        "-c:a",
        "copy",
        "-tag:v",
        "hvc1",
        "-bsf:v",
        "hevc_metadata=colour_primaries=9:transfer_characteristics=18:matrix_coefficients=9",
        "-movflags",
        "+faststart",
        step1_path,
    ]

    try:
        subprocess.run(cmd_ffmpeg, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        cmd_fallback = [
            "ffmpeg",
            "-y",
            "-itsscale",
            scale,
            "-i",
            input_path,
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            step1_path,
        ]
        subprocess.run(cmd_fallback, check=True)

    cmd_mp4box = [
        "MP4Box",
        "-add",
        f"{step1_path}#video:timescale=60000",
        "-add",
        f"{step1_path}#audio",
        "-brand",
        "mp42",
        "-ab",
        "isom",
        "-ab",
        "hvc1",
        "-inter",
        "500",
        "-new",
        output_path,
    ]

    try:
        subprocess.run(cmd_mp4box, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        shutil.copyfile(step1_path, output_path)

    background_tasks.add_task(cleanup_files, input_path, step1_path, output_path)

    return FileResponse(
        path=output_path,
        media_type="video/mp4",
        filename=f"kzmvv_hdr_60fps_{job_id[:6]}.mp4",
    )
