import os
import json
import subprocess
import uuid
import shutil
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import JSONResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

UPLOAD_FOLDER = "uploads"
OUTPUT_FOLDER = "outputs"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

def get_video_info(path: str):
    cmd = ["ffprobe", "-v", "quiet", "-print_format", "json",
           "-show_streams", "-show_format", path]
    result = subprocess.run(cmd, capture_output=True, text=True)
    data = json.loads(result.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise Exception("Video stream tapılmadı")
    return {
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "codec": video.get("codec_name", ""),
        "color_primaries": video.get("color_primaries", ""),
        "color_transfer": video.get("color_transfer", ""),
        "color_space": video.get("color_space", ""),
    }

def is_real_hdr(info):
    return info["color_transfer"] in ["smpte2084", "arib-std-b67"] and info["color_primaries"] == "bt2020"

def build_cmd(input_path, output_path, info):
    hdr = is_real_hdr(info)
    # Şaquli -> 1080x1920, üfüqi -> 1920x1080
    if info["height"] >= info["width"]:
        target_w, target_h = 1080, 1920
    else:
        target_w, target_h = 1920, 1080

    if hdr:
        vf = f"scale={target_w}:{target_h}:flags=lanczos,fps=60,format=yuv420p10le"
        return [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", vf,
            "-c:v", "libx265",
            "-preset", "medium",
            "-profile:v", "main10",
            "-crf", "18",
            "-maxrate", "35000k", "-bufsize", "70000k",
            "-pix_fmt", "yuv420p10le",
            "-color_primaries", info["color_primaries"],
            "-color_trc", info["color_transfer"],
            "-colorspace", info["color_space"] or "bt2020nc",
            "-g", "120", "-keyint_min", "120", "-sc_threshold", "0",
            "-r", "60", "-vsync", "cfr",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            "-tag:v", "hvc1",
            output_path
        ]
    else:
        vf = f"scale={target_w}:{target_h}:flags=lanczos,fps=60,format=yuv420p"
        return [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", vf,
            "-c:v", "libx264",
            "-preset", "slow",
            "-profile:v", "high",
            "-level:v", "5.1",
            "-crf", "18",
            "-maxrate", "25000k", "-bufsize", "50000k",
            "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-colorspace", "bt709",
            "-g", "120", "-keyint_min", "120", "-sc_threshold", "0",
            "-r", "60", "-vsync", "cfr",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            output_path
        ]

@app.get("/")
def root():
    return {"status": "ok", "message": "TikTok encoder işləyir"}

@app.post("/upload")
async def upload(video: UploadFile = File(...)):
    uid = str(uuid.uuid4())[:8]
    input_path = os.path.join(UPLOAD_FOLDER, f"{uid}_{video.filename}")
    output_path = os.path.join(OUTPUT_FOLDER, f"{uid}_tiktok_ready.mp4")
    with open(input_path, "wb") as f:
        shutil.copyfileobj(video.file, f)
    try:
        info = get_video_info(input_path)
        cmd = build_cmd(input_path, output_path, info)
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            return JSONResponse({"error": result.stderr[-2000:]}, status_code=500)
        return {
            "success": True,
            "is_hdr": is_real_hdr(info),
            "download_url": f"/download/{uid}_tiktok_ready.mp4",
            "info": info
        }
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

@app.get("/download/{filename}")
def download(filename: str):
    path = os.path.join(OUTPUT_FOLDER, filename)
    return FileResponse(path, filename=filename)
