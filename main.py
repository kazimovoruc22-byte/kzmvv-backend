import os
import json
import uuid
import shutil
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method Hybrid Engine")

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
    """
    TikTok-un yenidən sıxmaması üçün ümumi fayl həcmini ~47.5 MB altında saxlayır.
    """
    if duration_sec <= 0:
        return target_kbps
    max_total_bits = 47.5 * 8 * 1024 * 1024  # 47.5 MB
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 192
    return max(8000, min(target_kbps, max_video_kbps))


@app.get("/")
def health():
    return {"status": "ok", "engine": "KZMVV Hybrid (RTXFury + TikQuick + Vague Bypass)"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")  # standard | weekly | premium
):
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1] or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    encoded_path = os.path.join(job_dir, "encoded_hevc.mp4")
    raw_hevc_path = os.path.join(job_dir, "stream.h265")
    raw_aac_path = os.path.join(job_dir, "audio.aac")
    final_path = os.path.join(job_dir, f"kzmvv_{mode}_{job_id}.mp4")

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)
        is_4k_mode = mode in ("weekly", "premium")

        # Hədəf ölçülər və bitrate
        if is_4k_mode:
            target_w, target_h = (2160, 3840) if info["height"] >= info["width"] else (3840, 2160)
            desired_kbps = 34000  # 34 Mbps 4K
        else:
            target_w, target_h = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
            desired_kbps = 21000  # 21 Mbps 1080p

        safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
        buf_kbps = safe_kbps * 2

        # Video filtrləri (HDR yoxdursa HDR + canlı/parlaq rənglər əlavə olunur)
        vf_parts = [f"fps=60"]

        if info["width"] != target_w or info["height"] != target_h:
            vf_parts.append(f"scale={target_w}:{target_h}:flags=lanczos")

        if not info["is_hdr"]:
            if is_4k_mode:
                # 4K rejim + HDR yoxdursa: Parlaq, canlı Dolby Vision/HDR tonu + kəskinlik
                vf_parts.append("eq=contrast=1.14:saturation=1.28:brightness=0.03:gamma=1.04")
                vf_parts.append("unsharp=5:5:0.65:5:5:0.0")
            else:
                # 1080p rejim + HDR yoxdursa: Təbii canlı HLG HDR rəng balansı
                vf_parts.append("eq=contrast=1.08:saturation=1.18:brightness=0.02:gamma=1.02")
                vf_parts.append("unsharp=3:3:0.35:3:3:0.0")

        vf_parts.append("format=yuv420p10le")
        vf_string = ",".join(vf_parts)

        # x265 HDR10 / HLG + Dolby Vision 8.1 uyğun parametrlər
        x265_params = (
            "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:"
            "colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)"
            "R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:"
            "vbv-maxrate={0}:vbv-bufsize={1}:keyint=60:min-keyint=60:scenecut=0"
        ).format(safe_kbps, buf_kbps)

        ffmpeg_cmd = [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", vf_string,
            "-c:v", "libx265",
            "-preset", "fast",
            "-profile:v", "main10",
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
            ffmpeg_cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        else:
            ffmpeg_cmd += ["-an"]

        ffmpeg_cmd += [
            "-metadata", "encoder=Lavf60.16.100",
            "-metadata", "comment=TikTok-PreRendered-HEVC-60fps-HDR",
            "-movflags", "+faststart",
            encoded_path
        ]

        run_cmd(ffmpeg_cmd)

        # Vague Transcode + RTXFury + TikQuick konteyner mühəndisliyi (MP4Box)
        # 1) Raw HEVC və AAC çıxarırıq
        run_cmd(["ffmpeg", "-y", "-i", encoded_path, "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", raw_hevc_path])
        if info["has_audio"]:
            run_cmd(["ffmpeg", "-y", "-i", encoded_path, "-c:a", "copy", raw_aac_path])

        # 2) MP4Box ilə 60000 timescale, hvc1, dby1 (Dolby Vision uyğunluq) və fast-start moov atomu
        mp4box_cmd = [
            "MP4Box",
            "-add", f"{raw_hevc_path}:fps=60:timescale=60000:hdlr=vide:name=TikTok-HDR-60fps",
        ]
        if info["has_audio"] and os.path.exists(raw_aac_path):
            mp4box_cmd += ["-add", f"{raw_aac_path}:hdlr=soun"]

        # Major brand və kompatibil brendlər (TikTok transcode skip siqnalları)
        if is_4k_mode:
            mp4box_cmd += [
                "-brand", "mp42:0",
                "-ab", "isom", "-ab", "iso2", "-ab", "mp41", "-ab", "hvc1", "-ab", "dby1",
            ]
        else:
            mp4box_cmd += [
                "-brand", "mp42:0",
                "-ab", "isom", "-ab", "iso2", "-ab", "mp41", "-ab", "hvc1",
            ]

        mp4box_cmd += [
            "-inter", "500",
            "-itags", "tool=ByteDance-Transcode-60fps:encoder=Lavf60.16.100",
            final_path
        ]

        mp4_res = run_cmd(mp4box_cmd, check=False)
        output_to_send = final_path if (mp4_res.returncode == 0 and os.path.exists(final_path)) else encoded_path

        return FileResponse(
            path=output_to_send,
            media_type="video/mp4",
            filename=f"kzmvv_{mode}_{job_id}.mp4",
            headers={
                "X-KZMVV-HDR-Injected": "false" if info["is_hdr"] else "true",
                "X-KZMVV-Dolby-Vision": "true" if is_4k_mode else "false",
                "X-KZMVV-Bypass": "active"
            }
        )

    except subprocess.CalledProcessError as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Emal xətası: {e.stderr[-300:] if e.stderr else str(e)}"}
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
