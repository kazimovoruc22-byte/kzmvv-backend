import os
import re
import json
import uuid
import shutil
import struct
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method - Zilem Pure HLG & 4K Bypass Engine v4")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

WORK_DIR = "/tmp/kzmvv_jobs"
os.makedirs(WORK_DIR, exist_ok=True)


def run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=check)


def probe_video(path: str) -> dict:
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path
    ]
    res = run_cmd(cmd)
    data = json.loads(res.stdout)
    video_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    audio_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width", 1080))
    height = int(video_stream.get("height", 1920))
    pix_fmt = video_stream.get("pix_fmt", "")
    color_transfer = video_stream.get("color_transfer", "")
    color_primaries = video_stream.get("color_primaries", "")
    codec_name = video_stream.get("codec_name", "")
    duration = float(data.get("format", {}).get("duration", 10.0) or 10.0)
    file_size_mb = os.path.getsize(path) / (1024 * 1024)

    is_10bit = "10" in pix_fmt or "p10" in pix_fmt
    is_hdr = (
        color_transfer in ("smpte2084", "arib-std-b67")
        or color_primaries == "bt2020"
        or is_10bit
    )

    return {
        "width": width,
        "height": height,
        "pix_fmt": pix_fmt,
        "color_transfer": color_transfer,
        "codec_name": codec_name,
        "is_hdr": is_hdr,
        "has_audio": audio_stream is not None,
        "duration": duration,
        "file_size_mb": file_size_mb,
    }


def strip_dolby_vision_and_patch_atoms(file_path: str) -> None:
    """
    Zilem Method nüvəsi:
    1. MP4 stsd/hvc1 içindəki Dolby Vision (dvvC / dvcC) qutusunu neytrallaşdırır ki,
       fayl təmiz BT.2020 HLG (hvcC) kimi oxunsun və parlaqlıq kilidi açılsın.
    2. hvc1 compressorname sahəsini 'hvc1' edir.
    3. Lavf encoder izini neytrallaşdırır.
    """
    with open(file_path, "rb") as f:
        data = bytearray(f.read())

    # 1. dvvC / dvcC atomlarını 'free' (boş) atomuna çevir (ölçü və offset pozulmadan!)
    for dv_tag in (b"dvvC", b"dvcC"):
        idx = 0
        while True:
            pos = data.find(dv_tag, idx)
            if pos == -1:
                break
            if pos >= 4:
                box_size = struct.unpack(">I", data[pos - 4:pos])[0]
                if 8 <= box_size <= 256 and pos - 4 + box_size <= len(data):
                    data[pos:pos + 4] = b"free"
                    for i in range(pos + 4, pos - 4 + box_size):
                        data[i] = 0
            idx = pos + 4

    # 2. stsd qutusundakı hvc1 VisualSampleEntry compressorname sahəsinə \x04hvc1 yaz
    stsd_pos = data.find(b"stsd")
    if stsd_pos != -1:
        hvc1_pos = data.find(b"hvc1", stsd_pos)
        if hvc1_pos != -1 and hvc1_pos + 78 <= len(data):
            comp_offset = (hvc1_pos - 4) + 50
            comp_field = bytearray(32)
            comp_field[0] = 4
            comp_field[1:5] = b"hvc1"
            data[comp_offset:comp_offset + 32] = comp_field

    with open(file_path, "wb") as f:
        f.write(data)


def calc_safe_bitrate_kbps(duration_sec: float, target_kbps: int) -> int:
    if duration_sec <= 0:
        return target_kbps
    # TikTok 47 MB bypass həddi üçün təhlükəsiz maksimum bit sürəti
    max_total_bits = 46.5 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 256
    return max(16000, min(target_kbps, max_video_kbps))


@app.api_route("/", methods=["GET", "HEAD"])
def health():
    return {"status": "ok", "engine": "KZMVV Zilem Pure HLG & 4K Bypass Engine v4"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")
):
    job_id = uuid.uuid4().hex[:6]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1] or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    out_filename = f"kzmvv_{mode}_{job_id}.mp4"
    final_path = os.path.join(job_dir, out_filename)

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)
        is_premium_mode = mode in ("weekly", "premium")

        # 1) HEVC + HDR (4K və ya 1080p) və ölçü <= 47.4 MB -> İtkisiz Stream Copy + Dolby Vision Strip
        if info["is_hdr"] and info["codec_name"] == "hevc" and info["file_size_mb"] <= 47.4:
            cmd = [
                "ffmpeg", "-y",
                "-i", input_path,
                "-map", "0:v:0",
                "-c:v", "copy",
                "-tag:v", "hvc1",
            ]
            if info["has_audio"]:
                cmd += [
                    "-map", "0:a:0",
                    "-c:a", "copy",
                ]
            cmd += [
                "-map_metadata", "-1",
                "-map_chapters", "-1",
                "-fflags", "+bitexact",
                "-flags:v", "+bitexact",
                "-flags:a", "+bitexact",
                "-brand", "isom",
                "-movflags", "+faststart",
                final_path
            ]
            run_cmd(cmd)

        # 2) SDR mənbə və ya 47.4 MB-dan böyük fayl -> 60fps HEVC Main 10 (hvc1) + Təmiz BT.2020 HLG
        else:
            # Premium rejimdə 4K-nı qoru (əgər mənbə 4K-dırsa), Standard rejimdə 1080p et
            if is_premium_mode and max(info["width"], info["height"]) >= 2160:
                target_w, target_h = (2160, 3840) if info["height"] >= info["width"] else (3840, 2160)
                desired_kbps = 31500
            else:
                target_w, target_h = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
                desired_kbps = 23800 if is_premium_mode else 19500

            safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
            buf_kbps = safe_kbps * 2

            vf_parts = ["fps=60"]
            if info["width"] != target_w or info["height"] != target_h:
                vf_parts.append(f"scale={target_w}:{target_h}:flags=lanczos")

            if not info["is_hdr"]:
                if is_premium_mode:
                    vf_parts.append("eq=contrast=1.12:saturation=1.25:brightness=0.02:gamma=1.04")
                else:
                    vf_parts.append("eq=contrast=1.08:saturation=1.16:brightness=0.01:gamma=1.02")

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            x265_params = (
                "pools=1:frame-threads=1:rc-lookahead=5:"
                "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:"
                "colormatrix=bt2020nc:range=limited:"
                "vbv-maxrate={0}:vbv-bufsize={1}:keyint=60:min-keyint=60:scenecut=0"
            ).format(safe_kbps, buf_kbps)

            cmd = [
                "ffmpeg", "-y", "-threads", "1", "-i", input_path,
                "-map", "0:v:0",
                "-vf", vf_string,
                "-c:v", "libx265",
                "-preset", "ultrafast",
                "-profile:v", "main10",
                "-level:v", "5.1",
                "-tag:v", "hvc1",
                "-b:v", f"{safe_kbps}k",
                "-maxrate", f"{safe_kbps}k",
                "-bufsize", f"{buf_kbps}k",
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-color_range", "tv",
                "-x265-params", x265_params,
                "-r", "60",
                "-vsync", "cfr",
            ]
            if info["has_audio"]:
                cmd += [
                    "-map", "0:a:0",
                    "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
                ]
            else:
                cmd += ["-an"]

            cmd += [
                "-map_metadata", "-1",
                "-map_chapters", "-1",
                "-fflags", "+bitexact",
                "-flags:v", "+bitexact",
                "-flags:a", "+bitexact",
                "-brand", "isom",
                "-movflags", "+faststart",
                final_path
            ]
            run_cmd(cmd)

        strip_dolby_vision_and_patch_atoms(final_path)

        return FileResponse(
            path=final_path,
            media_type="video/mp4",
            filename=out_filename
        )

    except subprocess.CalledProcessError as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Emal xətası: {e.stderr[-250:] if e.stderr else str(e)}"}
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
