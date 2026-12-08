import os
import shutil
import subprocess
import tempfile
from fastapi import FastAPI, File, Form, UploadFile, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV MP4Box Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def cleanup_dir(path: str):
    shutil.rmtree(path, ignore_errors=True)


def run_cmd(cmd: list[str]):
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{proc.stderr}")


@app.get("/")
def health_check():
    return {"status": "ok", "engine": "KZMVV MP4Box HDR 60fps Engine"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("weekly"),
):
    tmp_dir = tempfile.mkdtemp(prefix="kzmvv_")
    background_tasks.add_task(cleanup_dir, tmp_dir)

    raw_path = os.path.join(tmp_dir, "input.mp4")
    hevc_raw = os.path.join(tmp_dir, "video.h265")
    aac_raw = os.path.join(tmp_dir, "audio.aac")
    final_path = os.path.join(tmp_dir, "kzmvv_final.mp4")

    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # TikTok-un server sıxmasını keçmək üçün optimal bitrate və 1080x1920 / 2160x3840 parametrləri
    if mode == "standard":
        scale_filter = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
        bitrate = "14M"
        maxrate = "16M"
        bufsize = "28M"
    elif mode == "premium":
        scale_filter = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
        bitrate = "18M"
        maxrate = "20M"
        bufsize = "36M"
    else:  # weekly
        scale_filter = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
        bitrate = "16M"
        maxrate = "18M"
        bufsize = "32M"

    try:
        # 1. Videonu təmiz HEVC 10-bit BT.2020 HLG raw axınına çıxarırıq (Lavf konteyner izi olmadan)
        run_cmd([
            "ffmpeg", "-y", "-i", raw_path,
            "-vf", f"{scale_filter},fps=60,format=yuv420p10le",
            "-c:v", "libx265",
            "-preset", "fast",
            "-b:v", bitrate,
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-x265-params", "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
            "-an",
            hevc_raw,
        ])

        # 2. Səsi ayrıca AAC LC 256k olaraq çıxarırıq
        run_cmd([
            "ffmpeg", "-y", "-i", raw_path,
            "-vn",
            "-c:a", "aac",
            "-b:a", "256k",
            "-ar", "48000",
            aac_raw,
        ])

        # 3. GPAC MP4Box ilə 60fps + 60000 timescale + hvc1 + Apple/MP4 atom strukturunda birləşdiririk
        run_cmd([
            "MP4Box",
            "-add", f"{hevc_raw}:fps=60:timescale=60000:hdlr=vide:name=Core Media Video",
            "-add", f"{aac_raw}:hdlr=soun:name=Core Media Audio",
            "-brand", "mp42",
            "-ab", "isom",
            "-ab", "iso2",
            "-ab", "mp41",
            "-new", final_path,
        ])

        return FileResponse(
            path=final_path,
            media_type="video/mp4",
            filename=f"kzmvv_{mode}_hdr_60fps.mp4",
        )

    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})
