import os
import json
import uuid
import shutil
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method - 1:1 RTXFury Clone Engine")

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
    }


def calc_safe_bitrate_kbps(duration_sec: float, target_kbps: int) -> int:
    if duration_sec <= 0:
        return target_kbps
    max_total_bits = 46.2 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 256
    return max(15000, min(target_kbps, max_video_kbps))


@app.api_route("/", methods=["GET", "HEAD"])
def health():
    return {"status": "ok", "engine": "KZMVV 1:1 RTX-Engine Active"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")
):
    job_id = uuid.uuid4().hex[:4]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1] or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    # RTXFury MediaInfo-dakı kimi dəqiq ad və struktur: rtx-optimized-xxxx -> kzmvv-optimized-xxxx.mp4
    out_filename = f"kzmvv-optimized-{job_id}.mp4"
    final_path = os.path.join(job_dir, out_filename)

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)
        is_premium_mode = mode in ("weekly", "premium")

        # 1) Video ARTİQ HEVC + HDR-dirsə -> 1:1 RTXFury Stream Copy (hevc hvc1 + Core Media Video/Audio + Lavf60.16.100)
        if info["is_hdr"] and info["codec_name"] == "hevc":
            cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-map", "0:v:0",
                "-c:v", "copy",
                "-tag:v", "hvc1",
                "-bsf:v", "hevc_metadata=colour_primaries=9:transfer_characteristics=18:matrix_coefficients=9:video_full_range_flag=0",
                "-metadata:s:v:0", "title=Core Media Video",
                "-metadata:s:v:0", "handler_name=Core Media Video",
            ]
            if info["has_audio"]:
                cmd += [
                    "-map", "0:a:0",
                    "-c:a", "copy",
                    "-metadata:s:a:0", "title=Core Media Audio",
                    "-metadata:s:a:0", "handler_name=Core Media Audio",
                ]
            cmd += [
                "-map_metadata", "-1",
                "-map_chapters", "-1",
                "-metadata", "encoder=Lavf60.16.100",
                "-brand", "isom",
                "-fflags", "+bitexact",
                final_path
            ]
            res = run_cmd(cmd, check=False)
            if res.returncode != 0:
                # Fallback: hevc_metadata olmadan təmiz stream copy
                cmd_fallback = [
                    "ffmpeg", "-y", "-i", input_path,
                    "-map", "0:v:0", "-c:v", "copy", "-tag:v", "hvc1",
                    "-metadata:s:v:0", "title=Core Media Video",
                    "-metadata:s:v:0", "handler_name=Core Media Video",
                ]
                if info["has_audio"]:
                    cmd_fallback += [
                        "-map", "0:a:0", "-c:a", "copy",
                        "-metadata:s:a:0", "title=Core Media Audio",
                        "-metadata:s:a:0", "handler_name=Core Media Audio",
                    ]
                cmd_fallback += [
                    "-map_metadata", "-1",
                    "-metadata", "encoder=Lavf60.16.100",
                    "-brand", "isom",
                    final_path
                ]
                run_cmd(cmd_fallback)

        # 2) Video SDR-dirsə (HDR yoxdursa) -> 1080x1920 60fps HEVC Main 10@L5 (hvc1) + BT.2020 HLG + Canlı Rənglər
        else:
            target_w, target_h = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
            desired_kbps = 23800 if is_premium_mode else 19500
            safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
            buf_kbps = safe_kbps * 2

            vf_parts = ["fps=60"]
            if info["width"] != target_w or info["height"] != target_h:
                vf_parts.append(f"scale={target_w}:{target_h}:flags=bilinear")

            if is_premium_mode:
                vf_parts.append("eq=contrast=1.14:saturation=1.28:brightness=0.03:gamma=1.05")
            else:
                vf_parts.append("eq=contrast=1.09:saturation=1.18:brightness=0.02:gamma=1.03")

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            x265_params = (
                "pools=1:frame-threads=1:rc-lookahead=5:"
                "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:"
                "colormatrix=bt2020nc:range=limited:"
                "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
                "max-cll=1000,400:vbv-maxrate={0}:vbv-bufsize={1}:keyint=60:min-keyint=60:scenecut=0"
            ).format(safe_kbps, buf_kbps)

            cmd = [
                "ffmpeg", "-y", "-threads", "1", "-i", input_path,
                "-vf", vf_string,
                "-c:v", "libx265",
                "-preset", "ultrafast",
                "-profile:v", "main10",
                "-level:v", "5.0",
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
                "-metadata:s:v:0", "title=Core Media Video",
                "-metadata:s:v:0", "handler_name=Core Media Video",
            ]
            if info["has_audio"]:
                cmd += [
                    "-c:a", "aac", "-b:a", "251k", "-ar", "48000",
                    "-metadata:s:a:0", "title=Core Media Audio",
                    "-metadata:s:a:0", "handler_name=Core Media Audio",
                ]
            else:
                cmd += ["-an"]

            cmd += [
                "-map_metadata", "-1",
                "-map_chapters", "-1",
                "-metadata", "encoder=Lavf60.16.100",
                "-brand", "isom",
                final_path
            ]
            run_cmd(cmd)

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
