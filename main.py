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
    return {"status": "ok", "engine": "KZMVV True 10-bit HLG HDR Transcoder"}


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

    # Əsl 10-bit HEVC (yuv420p10le) + BT.2020 HLG HDR + Sabit 60fps (CFR) kodlama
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
        "libx265",
        "-preset",
        "veryfast",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p10le",
        "-r",
        "60",
        "-vsync",
        "cfr",
        "-tag:v",
        "hvc1",
        "-x265-params",
        "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400",
        "-color_primaries",
        "bt2020",
        "-color_trc",
        "arib-std-b67",
        "-colorspace",
        "bt2020nc",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        output_path,
    ]

    subprocess.run(cmd_ffmpeg, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    background_tasks.add_task(cleanup_files, input_path, output_path)

    return FileResponse(
        path=output_path,
        media_type="video/mp4",
        filename=f"kzmvv_10bit_hdr_60fps_{job_id[:6]}.mp4",
    )
