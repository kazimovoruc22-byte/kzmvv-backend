import os
import shutil
import subprocess
import tempfile
from fastapi import FastAPI, File, Form, UploadFile, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV RTX-Style HDR Engine")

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
        "-show_entries", "stream=codec_name,pix_fmt,color_transfer,width,height",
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
    return {"status": "ok", "engine": "KZMVV RTX-Style HEVC Main10 HLG + MP4Box"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("standard"),
):
    tmp_dir = tempfile.mkdtemp(prefix="kzmvv_")
    background_tasks.add_task(cleanup_dir, tmp_dir)

    raw_path = os.path.join(tmp_dir, "input.mov")
    hevc_raw = os.path.join(tmp_dir, "video.h265")
    aac_raw = os.path.join(tmp_dir, "audio.aac")
    final_path = os.path.join(tmp_dir, "kzmvv_final.mp4")

    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    info = probe_video_stream(raw_path)
    codec = info.get("codec_name", "")
    pix_fmt = info.get("pix_fmt", "")
    width = int(info.get("width", 0) or 0)

    is_hevc_10bit = (codec == "hevc" and "10" in pix_fmt)

    try:
        if mode == "standard":
            # RTX-Optimized üslubu: 1080x1920 + 60fps + HEVC Main10 + HLG HDR
            run_cmd([
                "ffmpeg", "-y", "-i", raw_path,
                "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,fps=60,format=yuv420p10le",
                "-c:v", "libx265",
                "-profile:v", "main10",
                "-level:v", "5.0",
                "-preset", "ultrafast",
                "-threads", "2",
                "-b:v", "18M",
                "-maxrate", "22M",
                "-bufsize", "36M",
                "-x265-params", "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
                "-an",
                hevc_raw,
            ])

        elif mode == "weekly":
            # 4K HLG HDR (yüngül bitrate ilə) — artıq 4K 10-bit HEVC-dirsə remux, deyilsə 1080p Main10
            if is_hevc_10bit and width >= 2000:
                run_cmd([
                    "ffmpeg", "-y", "-i", raw_path,
                    "-c:v", "copy",
                    "-bsf:v", "hevc_mp4toannexb",
                    "-an",
                    hevc_raw,
                ])
            else:
                run_cmd([
                    "ffmpeg", "-y", "-i", raw_path,
                    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,fps=60,format=yuv420p10le",
                    "-c:v", "libx265",
                    "-profile:v", "main10",
                    "-level:v", "5.0",
                    "-preset", "ultrafast",
                    "-threads", "2",
                    "-b:v", "20M",
                    "-maxrate", "24M",
                    "-bufsize", "40M",
                    "-x265-params", "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
                    "-an",
                    hevc_raw,
                ])

        else:  # premium
            # Master rejim: 4K 10-bit-dirsə itkisiz MP4Box remux, adi videodursa kəskinlik + Main10 HLG
            if is_hevc_10bit and width >= 2000:
                run_cmd([
                    "ffmpeg", "-y", "-i", raw_path,
                    "-c:v", "copy",
                    "-bsf:v", "hevc_mp4toannexb",
                    "-an",
                    hevc_raw,
                ])
            else:
                run_cmd([
                    "ffmpeg", "-y", "-i", raw_path,
                    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,unsharp=5:5:0.6:5:5:0.0,fps=60,format=yuv420p10le",
                    "-c:v", "libx265",
                    "-profile:v", "main10",
                    "-level:v", "5.0",
                    "-preset", "ultrafast",
                    "-threads", "2",
                    "-b:v", "22M",
                    "-maxrate", "25M",
                    "-bufsize", "42M",
                    "-x265-params", "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
                    "-an",
                    hevc_raw,
                ])

        # Səs axını (AAC LC 256k 48kHz)
        run_cmd([
            "ffmpeg", "-y", "-i", raw_path,
            "-vn",
            "-c:a", "aac",
            "-b:a", "256k",
            "-ar", "48000",
            aac_raw,
        ])

        # MP4Box ilə hvc1 + 60000 timescale + Apple/MP4 atom strukturunda birləşdirmə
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
            filename=f"kzmvv_{mode}_rtx_hdr_60fps.mp4",
        )

    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})
