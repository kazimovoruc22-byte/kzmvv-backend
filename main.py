import os
import json
import uuid
import shutil
import subprocess
import traceback
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Stable HDR Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

WORK_DIR = "/tmp/kzmvv_jobs"
os.makedirs(WORK_DIR, exist_ok=True)


def log(msg: str):
    print(f"[KZMVV] {msg}", flush=True)


def run_cmd(cmd: list[str], check: bool = False) -> subprocess.CompletedProcess:
    log(f"Running: {' '.join(cmd[:8])}...")
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=check
    )


def probe_video(path: str) -> dict:
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path
    ]
    res = run_cmd(cmd)
    if res.returncode != 0:
        log(f"ffprobe failed: {res.stderr[-300:]}")
        raise Exception("ffprobe failed")

    data = json.loads(res.stdout)
    video_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    audio_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width", 1080))
    height = int(video_stream.get("height", 1920))
    pix_fmt = video_stream.get("pix_fmt", "")
    color_transfer = (video_stream.get("color_transfer") or "").lower()
    color_primaries = (video_stream.get("color_primaries") or "").lower()
    codec_name = (video_stream.get("codec_name") or "").lower()
    duration = float(data.get("format", {}).get("duration", 10.0) or 10.0)

    is_10bit = "10" in pix_fmt or "p10" in pix_fmt
    is_hdr = (
        color_transfer in ("smpte2084", "arib-std-b67", "hlg")
        or color_primaries in ("bt2020", "bt.2020")
        or is_10bit
    )

    max_dim = max(width, height)
    is_4k = max_dim >= 2160

    return {
        "width": width,
        "height": height,
        "pix_fmt": pix_fmt,
        "color_transfer": color_transfer,
        "codec_name": codec_name,
        "is_hdr": is_hdr,
        "is_10bit": is_10bit,
        "is_4k": is_4k,
        "has_audio": audio_stream is not None,
        "duration": duration,
        "max_dim": max_dim,
    }


def calc_safe_bitrate_kbps(duration_sec: float, target_kbps: int) -> int:
    if duration_sec <= 0:
        return target_kbps
    max_total_bits = 45.0 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 192
    return max(8000, min(target_kbps, max_video_kbps))


@app.get("/")
def health():
    return {"status": "ok", "engine": "KZMVV Stable HDR"}


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")
):
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    log(f"=== New job {job_id} | mode={mode} | file={file.filename} ===")

    ext = os.path.splitext(file.filename or "input.mp4")[1].lower() or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    encoded_path = os.path.join(job_dir, "encoded.mp4")
    final_path = os.path.join(job_dir, f"kzmvv_{mode}_{job_id}.mp4")

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        file_size = os.path.getsize(input_path)
        log(f"Input saved: {file_size / 1024 / 1024:.1f} MB")

        info = probe_video(input_path)
        log(f"Probe: {info['width']}x{info['height']} | codec={info['codec_name']} | hdr={info['is_hdr']} | 4k={info['is_4k']} | dur={info['duration']:.1f}s")

        is_vertical = info["height"] >= info["width"]

        if info["is_4k"]:
            target_w = 2160 if is_vertical else 3840
            target_h = 3840 if is_vertical else 2160
            desired_kbps = 20000
        else:
            target_w = 1080 if is_vertical else 1920
            target_h = 1920 if is_vertical else 1080
            desired_kbps = 15000

        safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
        log(f"Target: {target_w}x{target_h} @ {safe_kbps}kbps")

        # CASE 1: Already good HEVC+HDR → just remux
        already_good = (
            info["is_hdr"]
            and info["codec_name"] == "hevc"
            and info["max_dim"] in (1920, 2160, 3840)
        )

        if already_good:
            log("CASE 1: Already good HEVC+HDR → copy + tag")
            cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-c:v", "copy", "-tag:v", "hvc1",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart",
                encoded_path
            ]
            res = run_cmd(cmd)
            if res.returncode != 0 or not os.path.exists(encoded_path):
                log("Copy failed, using original")
                shutil.copyfile(input_path, encoded_path)
        else:
            log("CASE 2: Converting to HLG HDR")
            vf_parts = ["fps=60"]

            if info["width"] != target_w or info["height"] != target_h:
                vf_parts.append(f"scale={target_w}:{target_h}:flags=lanczos")

            if not info["is_hdr"]:
                if info["is_4k"]:
                    vf_parts.append("eq=contrast=1.20:saturation=1.35:brightness=0.04:gamma=1.06")
                else:
                    vf_parts.append("eq=contrast=1.14:saturation=1.25:brightness=0.03:gamma=1.04")

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            x265_params = (
                f"pools=1:frame-threads=1:rc-lookahead=8:"
                f"hdr-opt=1:repeat-headers=1:"
                f"colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:"
                f"master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
                f"max-cll=1000,400:"
                f"vbv-maxrate={safe_kbps}:vbv-bufsize={safe_kbps*2}:"
                f"keyint=60:min-keyint=60:scenecut=0"
            )

            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-i", input_path,
                "-vf", vf_string,
                "-c:v", "libx265",
                "-preset", "ultrafast",
                "-profile:v", "main10",
                "-tag:v", "hvc1",
                "-b:v", f"{safe_kbps}k",
                "-maxrate", f"{safe_kbps}k",
                "-bufsize", f"{safe_kbps*2}k",
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-color_range", "tv",
                "-x265-params", x265_params,
                "-r", "60",
                "-vsync", "cfr",
            ]

            if info["has_audio"]:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
            else:
                cmd += ["-an"]

            cmd += ["-movflags", "+faststart", encoded_path]

            res = run_cmd(cmd)
            if res.returncode != 0 or not os.path.exists(encoded_path):
                log(f"Encode failed: {res.stderr[-400:] if res.stderr else 'no stderr'}")
                # Last resort fallback
                fallback = [
                    "ffmpeg", "-y", "-i", input_path,
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-b:v", "8000k",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    encoded_path
                ]
                run_cmd(fallback)

        # Final packaging
        output_to_send = encoded_path

        if os.path.exists(encoded_path):
            # Try MP4Box if available
            raw_hevc = os.path.join(job_dir, "v.h265")
            raw_aac = os.path.join(job_dir, "a.aac")

            run_cmd([
                "ffmpeg", "-y", "-i", encoded_path,
                "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", "-an", raw_hevc
            ])

            has_raw_audio = False
            if info["has_audio"]:
                r = run_cmd([
                    "ffmpeg", "-y", "-i", encoded_path,
                    "-c:a", "copy", "-vn", raw_aac
                ])
                has_raw_audio = r.returncode == 0 and os.path.exists(raw_aac)

            if os.path.exists(raw_hevc):
                mp4box_cmd = [
                    "MP4Box",
                    "-add", f"{raw_hevc}:fps=60:timescale=60000:hdlr=vide:name=Core Media Video",
                ]
                if has_raw_audio:
                    mp4box_cmd += ["-add", f"{raw_aac}:hdlr=soun:name=Core Media Audio"]
                mp4box_cmd += [
                    "-brand", "mp42:0",
                    "-ab", "isom", "-ab", "iso2", "-ab", "mp41", "-ab", "hvc1",
                    "-inter", "500",
                    final_path
                ]
                r = run_cmd(mp4box_cmd)
                if r.returncode == 0 and os.path.exists(final_path):
                    output_to_send = final_path
                    log("MP4Box packaging successful")
                else:
                    log("MP4Box failed, using encoded file")

        out_size = os.path.getsize(output_to_send) if os.path.exists(output_to_send) else 0
        log(f"Output ready: {out_size / 1024 / 1024:.1f} MB → sending")

        return FileResponse(
            path=output_to_send,
            media_type="video/mp4",
            filename=f"kzmvv_{mode}_{job_id}.mp4"
        )

    except Exception as e:
        log(f"EXCEPTION: {str(e)}")
        log(traceback.format_exc())
        return JSONResponse(status_code=500, content={"error": str(e)})
