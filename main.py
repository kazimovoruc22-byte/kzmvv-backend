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


def probe_video_stream(input_path: str) -> dict:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,pix_fmt,color_transfer,r_frame_rate,width,height",
        "-of", "default=noprint_wrappers=1",
        input_path,
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    info = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip()
    return info


@app.get("/")
def health_check():
    return {"status": "ok", "engine": "KZMVV MP4Box + FFmpeg HDR 60fps"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("weekly"),
):
    tmp_dir = tempfile.mkdtemp(prefix="kzmvv_")
    background_tasks.add_task(cleanup_dir, tmp_dir)

    raw_path = os.path.join(tmp_dir, "input.mp4")
    hvc1_path = os.path.join(tmp_dir, "stage1_hvc1.mp4")
    final_path = os.path.join(tmp_dir, "kzmvv_final.mp4")

    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    info = probe_video_stream(raw_path)
    codec = info.get("codec_name", "")
    pix_fmt = info.get("pix_fmt", "")
    transfer = info.get("color_transfer", "")

    # Rejimə uyğun hədəf parametrlər
    if mode == "standard":
        scale_filter = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
        target_fps = "60"
        bitrate = "24M"
        maxrate = "28M"
        bufsize = "48M"
        timescale = "60000"
    elif mode == "premium":
        scale_filter = "scale=2160:3840:force_original_aspect_ratio=decrease,pad=2160:3840:(ow-iw)/2:(oh-ih)/2"
        target_fps = "60"
        bitrate = "34M"
        maxrate = "38M"
        bufsize = "68M"
        timescale = "60000"
    else:  # weekly (4K 60fps)
        scale_filter = "scale=2160:3840:force_original_aspect_ratio=decrease,pad=2160:3840:(ow-iw)/2:(oh-ih)/2"
        target_fps = "60"
        bitrate = "28M"
        maxrate = "32M"
        bufsize = "56M"
        timescale = "60000"

    is_already_hevc_10bit_hdr = (
        codec == "hevc"
        and "10" in pix_fmt
        and transfer in ("arib-std-b67", "smpte2084")
    )

    try:
        if is_already_hevc_10bit_hdr:
            # Videoda artıq VN-dən çıxan 10-bit HDR HEVC varsa, keyfiyyəti itirmədən birbaşa hvc1 + HDR atomlarını kilidləyirik
            run_cmd([
                "ffmpeg", "-y", "-i", raw_path,
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "320k",
                "-tag:v", "hvc1",
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-movflags", "+faststart",
                hvc1_path,
            ])
        else:
            # 8-bit SDR və ya H.264 gəlibsə, 10-bit HLG HDR HEVC 60fps formatına çeviririk
            run_cmd([
                "ffmpeg", "-y", "-i", raw_path,
                "-vf", f"{scale_filter},fps={target_fps},format=yuv420p10le",
                "-c:v", "libx265",
                "-preset", "fast",
                "-b:v", bitrate,
                "-maxrate", maxrate,
                "-bufsize", bufsize,
                "-tag:v", "hvc1",
                "-x265-params", "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-c:a", "aac", "-b:a", "320k",
                "-movflags", "+faststart",
                hvc1_path,
            ])

        # GPAC MP4Box ilə atom strukturunu və 60000 timescale-i tam re-index edirik
        run_cmd([
            "MP4Box",
            "-add", f"{hvc1_path}#video:timescale={timescale}",
            "-add", f"{hvc1_path}#audio",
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
