import os
import json
import uuid
import shutil
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method - RTXFury + Compressbase + Vague Engine")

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
    max_total_bits = 44.5 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 256
    return max(12000, min(target_kbps, max_video_kbps))


@app.api_route("/", methods=["GET", "HEAD"])
def health():
    return {"status": "ok", "engine": "KZMVV Hybrid (RTXFury + Compressbase + Vague)"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")  # standard | weekly | premium
):
    job_id = uuid.uuid4().hex[:8]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1] or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    core_mp4_path = os.path.join(job_dir, f"rtx-kzmvv-{job_id}.mp4")
    vague_ts_mp4_path = os.path.join(job_dir, f"kzmvv-{job_id}.mp4")

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)
        is_premium_mode = mode in ("weekly", "premium")

        # 1-Cİ MƏRHƏLƏ: RTXFury & Compressbase eyni strukturu (Core Media Video/Audio + HEVC Main 10 HLG)
        if info["is_hdr"] and info["codec_name"] == "hevc":
            # Video artıq HEVC HDR-dirsə (VN / iPhone HDR), orijinal yüksək bitrate-i (-c:v copy) 100% qoruyuruq!
            cmd_step1 = [
                "ffmpeg", "-y", "-i", input_path,
                "-map", "0:v:0",
                "-c:v", "copy",
                "-tag:v", "hvc1",
                "-metadata:s:v:0", "title=Core Media Video",
                "-metadata:s:v:0", "handler_name=Core Media Video",
            ]
            if info["has_audio"]:
                cmd_step1 += [
                    "-map", "0:a:0",
                    "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
                    "-metadata:s:a:0", "title=Core Media Audio",
                    "-metadata:s:a:0", "handler_name=Core Media Audio",
                ]
            cmd_step1 += [
                "-brand", "isom",
                "-metadata", "encoder=Lavf60.16.100",
                "-metadata", "comment=Patched by KZMVV Method",
                "-movflags", "+faststart",
                core_mp4_path
            ]
            run_cmd(cmd_step1)
        else:
            # Video SDR-dirsə (HDR açıq deyilsə) -> 1080x1920 60fps HEVC Main 10 HLG + Canlı Rənglər
            target_w, target_h = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
            desired_kbps = 23500 if is_premium_mode else 18500
            safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
            buf_kbps = safe_kbps * 2

            vf_parts = ["fps=60"]
            if info["width"] != target_w or info["height"] != target_h:
                vf_parts.append(f"scale={target_w}:{target_h}:flags=bilinear")

            if is_premium_mode:
                # 4K / Premium rejimdə daha parlaq və canlı HDR tonu
                vf_parts.append("eq=contrast=1.14:saturation=1.28:brightness=0.03:gamma=1.05")
            else:
                # 1080p rejimdə təbii HLG HDR tonu
                vf_parts.append("eq=contrast=1.09:saturation=1.18:brightness=0.02:gamma=1.03")

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            x265_params = (
                "pools=1:frame-threads=1:rc-lookahead=5:"
                "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:"
                "colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)"
                "R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:"
                "vbv-maxrate={0}:vbv-bufsize={1}:keyint=60:min-keyint=60:scenecut=0"
            ).format(safe_kbps, buf_kbps)

            cmd_step1 = [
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
                cmd_step1 += [
                    "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
                    "-metadata:s:a:0", "title=Core Media Audio",
                    "-metadata:s:a:0", "handler_name=Core Media Audio",
                ]
            else:
                cmd_step1 += ["-an"]

            cmd_step1 += [
                "-metadata", "encoder=Lavf60.16.100",
                "-metadata", "comment=Patched by KZMVV Method",
                "-movflags", "+faststart",
                core_mp4_path
            ]
            run_cmd(cmd_step1)

        # 2-Cİ MƏRHƏLƏ: Premium/4K rejimdə Vague Transcode üsulu (MPEG-TS konteynerinə .mp4 uzantısı ilə paketləmə)
        # TikTok Studio Web bu formatı "pre-rendered stream" kimi görüb yenidən 720p-yə sıxmır!
        if is_premium_mode:
            cmd_vague = [
                "ffmpeg", "-y", "-i", core_mp4_path,
                "-c:v", "copy",
                "-bsf:v", "hevc_mp4toannexb",
            ]
            if info["has_audio"]:
                cmd_vague += ["-c:a", "copy"]
            cmd_vague += [
                "-f", "mpegts",
                vague_ts_mp4_path
            ]
            res_vague = run_cmd(cmd_vague, check=False)
            output_to_send = vague_ts_mp4_path if (res_vague.returncode == 0 and os.path.exists(vague_ts_mp4_path)) else core_mp4_path
        else:
            output_to_send = core_mp4_path

        return FileResponse(
            path=output_to_send,
            media_type="video/mp4",
            filename=f"kzmvv-{mode}-{job_id}.mp4"
        )

    except subprocess.CalledProcessError as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Emal xətası: {e.stderr[-250:] if e.stderr else str(e)}"}
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
