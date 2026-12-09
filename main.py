import os
import json
import uuid
import shutil
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method True HLG HDR Engine")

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
    max_total_bits = 45.0 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 192
    return max(10000, min(target_kbps, max_video_kbps))


@app.get("/")
def health():
    return {"status": "ok", "engine": "KZMVV HLG HDR 10-bit Ready"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")
):
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1] or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    encoded_path = os.path.join(job_dir, "encoded_hdr.mp4")
    raw_hevc_path = os.path.join(job_dir, "stream.h265")
    raw_aac_path = os.path.join(job_dir, "audio.aac")
    final_path = os.path.join(job_dir, f"kzmvv_{mode}_{job_id}.mp4")

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)
        is_4k_mode = mode in ("weekly", "premium")

        # TikTok-un re-encode etmədən HDR-i aktivləşdirdiyi ən stabil ölçü: 1080x1920 (və ya 4K rejimdə 1080x1920 yüksək bitrate)
        target_w, target_h = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
        desired_kbps = 18500 if is_4k_mode else 15500
        safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
        buf_kbps = safe_kbps * 2

        # Əgər video ARTİQ HEVC + HDR + 1080p-dirsə, orijinal HDR axınına toxunmuruq
        if info["is_hdr"] and info["codec_name"] == "hevc" and max(info["width"], info["height"]) == 1920:
            copy_cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-c:v", "copy", "-tag:v", "hvc1",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart",
                encoded_path
            ]
            res = run_cmd(copy_cmd, check=False)
            if res.returncode != 0:
                shutil.copyfile(input_path, encoded_path)
        else:
            # SDR və ya 4K videonu həqiqi 10-bit HLG HDR (bt2020 / arib-std-b67) formatına çeviririk
            vf_parts = ["fps=60"]
            if info["width"] != target_w or info["height"] != target_h:
                vf_parts.append(f"scale={target_w}:{target_h}:flags=lanczos")

            if not info["is_hdr"]:
                # SDR -> HLG HDR ton xəritələmə + canlı rəng və kəskinlik
                if is_4k_mode:
                    vf_parts.append("eq=contrast=1.12:saturation=1.25:brightness=0.03:gamma=1.05")
                    vf_parts.append("unsharp=5:5:0.60:5:5:0.0")
                else:
                    vf_parts.append("eq=contrast=1.08:saturation=1.16:brightness=0.02:gamma=1.03")
                    vf_parts.append("unsharp=3:3:0.35:3:3:0.0")

                vf_parts.append("colorspace=all=bt2020:trc=arib-std-b67:space=bt2020nc:primaries=bt2020:iall=bt709:fast=1")

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            x265_params = (
                "pools=1:frame-threads=1:rc-lookahead=8:"
                "hdr-opt=1:repeat-headers=1:colorprim=bt2020:transfer=arib-std-b67:"
                "colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)"
                "R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:"
                "vbv-maxrate={0}:vbv-bufsize={1}:keyint=60:min-keyint=60:scenecut=0"
            ).format(safe_kbps, buf_kbps)

            ffmpeg_cmd = [
                "ffmpeg", "-y", "-threads", "1", "-i", input_path,
                "-vf", vf_string,
                "-c:v", "libx265",
                "-preset", "superfast",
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
                "-movflags", "+faststart",
                encoded_path
            ]

            res = run_cmd(ffmpeg_cmd, check=False)
            if res.returncode != 0:
                # Əgər giriş videosunda colorspace tag-i yoxdursa (iall=bt709 xəta versə), birbaşa format=yuv420p10le ilə encode edirik
                fallback_vf = [p for p in vf_parts if not p.startswith("colorspace=")]
                ffmpeg_cmd[ffmpeg_cmd.index("-vf") + 1] = ",".join(fallback_vf)
                run_cmd(ffmpeg_cmd)

        # MP4Box ilə 60000 timescale + hvc1 + faststart moov
        run_cmd(["ffmpeg", "-y", "-i", encoded_path, "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", raw_hevc_path])
        if info["has_audio"]:
            run_cmd(["ffmpeg", "-y", "-i", encoded_path, "-c:a", "copy", raw_aac_path], check=False)

        mp4box_cmd = [
            "MP4Box",
            "-add", f"{raw_hevc_path}:fps=60:timescale=60000:hdlr=vide:name=Core Media Video",
        ]
        if info["has_audio"] and os.path.exists(raw_aac_path):
            mp4box_cmd += ["-add", f"{raw_aac_path}:hdlr=soun:name=Core Media Audio"]

        mp4box_cmd += [
            "-brand", "mp42:0",
            "-ab", "isom", "-ab", "iso2", "-ab", "mp41", "-ab", "hvc1",
            "-inter", "500",
            "-itags", "tool=Lavf60.16.100",
            final_path
        ]

        mp4_res = run_cmd(mp4box_cmd, check=False)
        output_to_send = final_path if (mp4_res.returncode == 0 and os.path.exists(final_path)) else encoded_path

        return FileResponse(
            path=output_to_send,
            media_type="video/mp4",
            filename=f"kzmvv_{mode}_{job_id}.mp4"
        )

    except subprocess.CalledProcessError as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Emal xətası: {e.stderr[-250:] if e.stderr else str(e)}"}
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
