import os
import json
import uuid
import shutil
import subprocess
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV + Vague + RTX Fury HLG HDR Engine")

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
    data = json.loads(res.stdout)

    video_stream = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"),
        {}
    )
    audio_stream = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "audio"),
        None
    )

    width = int(video_stream.get("width", 1080))
    height = int(video_stream.get("height", 1920))
    pix_fmt = video_stream.get("pix_fmt", "")
    color_transfer = (video_stream.get("color_transfer") or "").lower()
    color_primaries = (video_stream.get("color_primaries") or "").lower()
    color_space = (video_stream.get("color_space") or "").lower()
    codec_name = (video_stream.get("codec_name") or "").lower()
    duration = float(data.get("format", {}).get("duration", 10.0) or 10.0)
    bitrate = int(data.get("format", {}).get("bit_rate", 0) or 0)

    is_10bit = "10" in pix_fmt or "p10" in pix_fmt or "yuv420p10" in pix_fmt
    is_hdr = (
        color_transfer in ("smpte2084", "arib-std-b67", "smpte2084", "hlg")
        or color_primaries in ("bt2020", "bt.2020")
        or "bt2020" in color_space
        or is_10bit
    )

    max_dim = max(width, height)
    is_4k = max_dim >= 2160
    is_1080 = 1080 <= max_dim <= 1920

    return {
        "width": width,
        "height": height,
        "pix_fmt": pix_fmt,
        "color_transfer": color_transfer,
        "color_primaries": color_primaries,
        "codec_name": codec_name,
        "is_hdr": is_hdr,
        "is_10bit": is_10bit,
        "is_4k": is_4k,
        "is_1080": is_1080,
        "has_audio": audio_stream is not None,
        "duration": duration,
        "bitrate": bitrate,
        "max_dim": max_dim,
    }


def calc_safe_bitrate_kbps(duration_sec: float, target_kbps: int) -> int:
    """Render.com və free tier üçün təhlükəsiz bitrate limiti"""
    if duration_sec <= 0:
        return target_kbps
    # ~45 MB maksimum fayl ölçüsü (Render free + TikTok rahat qəbul etsin)
    max_total_bits = 45.0 * 8 * 1024 * 1024
    max_video_kbps = int((max_total_bits / duration_sec) / 1000) - 192
    return max(8000, min(target_kbps, max_video_kbps))


def cleanup_job(job_dir: str):
    try:
        if os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)
    except Exception:
        pass


@app.get("/")
def health():
    return {
        "status": "ok",
        "engine": "KZMVV + Vague + RTXFury HLG/DV Ready",
        "features": [
            "auto-hdr-detect",
            "sdr-to-hlg",
            "4k-dolby-style",
            "container-bypass"
        ]
    }


@app.post("/optimize")
async def optimize_video(
    file: UploadFile = File(...),
    mode: str = Form("premium")
):
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "input.mp4")[1].lower() or ".mp4"
    input_path = os.path.join(job_dir, f"in{ext}")
    encoded_path = os.path.join(job_dir, "encoded.mp4")
    raw_hevc_path = os.path.join(job_dir, "stream.h265")
    raw_aac_path = os.path.join(job_dir, "audio.aac")
    final_path = os.path.join(job_dir, f"kzmvv_{mode}_{job_id}.mp4")

    try:
        with open(input_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        info = probe_video(input_path)

        # Hədəf resolution
        is_vertical = info["height"] >= info["width"]
        if info["is_4k"]:
            # 4K saxlayırıq (və ya 2160 uzun tərəf)
            target_w = 2160 if is_vertical else 3840
            target_h = 3840 if is_vertical else 2160
            desired_kbps = 22000 if mode in ("premium", "weekly") else 18000
        else:
            # 1080p
            target_w = 1080 if is_vertical else 1920
            target_h = 1920 if is_vertical else 1080
            desired_kbps = 16000 if mode in ("premium", "weekly") else 13000

        safe_kbps = calc_safe_bitrate_kbps(info["duration"], desired_kbps)
        buf_kbps = safe_kbps * 2

        # =========================================================
        # CASE 1: Artıq HEVC + HDR + düzgün ölçüdə → yalnız container düzəlt (Vague style)
        # =========================================================
        already_good = (
            info["is_hdr"]
            and info["codec_name"] == "hevc"
            and info["max_dim"] in (1920, 2160, 3840)
        )

        if already_good:
            # Sadəcə tag + faststart + audio düzəlt
            copy_cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-c:v", "copy",
                "-tag:v", "hvc1",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart",
                "-metadata", "encoder=Lavf60.16.100",
                encoded_path
            ]
            res = run_cmd(copy_cmd, check=False)
            if res.returncode != 0 or not os.path.exists(encoded_path):
                shutil.copyfile(input_path, encoded_path)

        else:
            # =========================================================
            # CASE 2: SDR və ya uyğunsuz → 10-bit HLG HDR-ə çevir
            # =========================================================
            vf_parts = ["fps=60"]

            # Scale yalnız lazım olanda
            if info["width"] != target_w or info["height"] != target_h:
                # keyfiyyətli scale
                vf_parts.append(
                    f"scale={target_w}:{target_h}:flags=lanczos:force_original_aspect_ratio=disable"
                )

            # SDR-dirsə rəng və parlaqlıq artır (Dolby Vision üslubu)
            if not info["is_hdr"]:
                if info["is_4k"]:
                    # 4K üçün daha güclü "Dolby Vision" look
                    vf_parts.append(
                        "eq=contrast=1.18:saturation=1.32:brightness=0.04:gamma=1.06"
                    )
                else:
                    # 1080p üçün balanslı HDR look
                    vf_parts.append(
                        "eq=contrast=1.12:saturation=1.22:brightness=0.025:gamma=1.04"
                    )

            vf_parts.append("format=yuv420p10le")
            vf_string = ",".join(vf_parts)

            # x265 parametrləri – HDR + Vague/RTX üslubu
            x265_params = (
                "pools=1:frame-threads=1:rc-lookahead=10:"
                "hdr-opt=1:repeat-headers=1:"
                "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:"
                "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
                "max-cll=1000,400:"
                f"vbv-maxrate={safe_kbps}:vbv-bufsize={buf_kbps}:"
                "keyint=60:min-keyint=60:scenecut=0:"
                "aud=1:hrd=1"
            )

            ffmpeg_cmd = [
                "ffmpeg", "-y",
                "-threads", "2",
                "-i", input_path,
                "-vf", vf_string,
                "-c:v", "libx265",
                "-preset", "veryfast",          # ultrafast-dan bir az yaxşı keyfiyyət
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
                ffmpeg_cmd += [
                    "-c:a", "aac",
                    "-b:a", "192k",
                    "-ar", "48000",
                    "-ac", "2"
                ]
            else:
                ffmpeg_cmd += ["-an"]

            ffmpeg_cmd += [
                "-metadata", "encoder=Lavf60.16.100",
                "-movflags", "+faststart",
                encoded_path
            ]

            res = run_cmd(ffmpeg_cmd, check=False)
            if res.returncode != 0 or not os.path.exists(encoded_path):
                # Fallback: sadə 10-bit convert
                fallback = [
                    "ffmpeg", "-y", "-i", input_path,
                    "-vf", "fps=60,format=yuv420p10le",
                    "-c:v", "libx265", "-preset", "ultrafast",
                    "-profile:v", "main10", "-tag:v", "hvc1",
                    "-b:v", f"{safe_kbps}k",
                    "-color_primaries", "bt2020",
                    "-color_trc", "arib-std-b67",
                    "-colorspace", "bt2020nc",
                    "-movflags", "+faststart",
                    encoded_path
                ]
                run_cmd(fallback, check=False)

        # =========================================================
        # Vague + TikQuick + RTX Fury üslubu: MP4Box ilə xüsusi paketləmə
        # =========================================================
        output_to_send = encoded_path

        if os.path.exists(encoded_path):
            # Raw HEVC çıxar
            run_cmd([
                "ffmpeg", "-y", "-i", encoded_path,
                "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb",
                "-an", raw_hevc_path
            ], check=False)

            if info["has_audio"]:
                run_cmd([
                    "ffmpeg", "-y", "-i", encoded_path,
                    "-c:a", "copy", "-vn", raw_aac_path
                ], check=False)

            if os.path.exists(raw_hevc_path):
                mp4box_cmd = [
                    "MP4Box",
                    "-add", f"{raw_hevc_path}:fps=60:timescale=60000:hdlr=vide:name=Core Media Video",
                ]

                if info["has_audio"] and os.path.exists(raw_aac_path):
                    mp4box_cmd += [
                        "-add", f"{raw_aac_path}:hdlr=soun:name=Core Media Audio"
                    ]

                mp4box_cmd += [
                    "-brand", "mp42:0",
                    "-ab", "isom",
                    "-ab", "iso2",
                    "-ab", "mp41",
                    "-ab", "hvc1",
                    "-inter", "500",
                    "-itags", "tool=Lavf60.16.100",
                    final_path
                ]

                mp4_res = run_cmd(mp4box_cmd, check=False)

                if mp4_res.returncode == 0 and os.path.exists(final_path):
                    output_to_send = final_path
                else:
                    # MP4Box yoxdursa və ya uğursuzdursa – sadə faststart
                    simple_final = os.path.join(job_dir, f"final_{job_id}.mp4")
                    run_cmd([
                        "ffmpeg", "-y", "-i", encoded_path,
                        "-c", "copy",
                        "-tag:v", "hvc1",
                        "-movflags", "+faststart",
                        simple_final
                    ], check=False)
                    if os.path.exists(simple_final):
                        output_to_send = simple_final

        # Faylı qaytar
        return FileResponse(
            path=output_to_send,
            media_type="video/mp4",
            filename=f"kzmvv_{mode}_{job_id}.mp4",
            background=None  # Render-də bəzən lazım olur
        )

    except subprocess.CalledProcessError as e:
        err = e.stderr[-400:] if e.stderr else str(e)
        return JSONResponse(
            status_code=500,
            content={"error": f"Emal xətası: {err}"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )
    finally:
        # Diski təmiz saxla (Render üçün vacibdir)
        # Qeyd: FileResponse göndərildikdən sonra silmək üçün background task lazımdır,
        # amma sadəlik üçün indi silmirik. İstəsən BackgroundTasks əlavə edə bilərik.
        pass
