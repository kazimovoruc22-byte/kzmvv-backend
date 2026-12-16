import os
import json
import uuid
import shutil
import struct
import subprocess
from fastapi import FastAPI, File, Form, UploadFile, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="KZMVV Method - RTXFury Container & Metadata Bypass Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

WORK_DIR = "/tmp/kzmvv_jobs"
os.makedirs(WORK_DIR, exist_ok=True)


def cleanup_job(job_dir: str):
    """Fayl istifadəçiyə göndərildikdən sonra serverin yaddaşını təmizləyir."""
    try:
        if os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)
    except Exception:
        pass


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


def apply_rtxfury_atom_patch(file_path: str, is_hdr: bool) -> None:
    """
    RTXFury Konteyner və Atom Patcher:
    1. Apple / VN Dolby Vision əlavə qutularını (dvvC / dvcC) 'free' qutusuna çevirir
       ki, TikTok faylı sıxmadan təmiz HEVC (hvc1) 10-bit HLG/BT.2020 kimi oxusun.
    2. Encoder izlərini (Lavf / Apple QuickTime) təmizləyir və compressorname-i 'hvc1' edir.
    3. 'moov' başlığındakı timescale strukturunu qoruyaraq faststart uyğunluğunu sabitləyir.
    """
    with open(file_path, "rb") as f:
        data = bytearray(f.read())

    # 1. dvvC / dvcC atomlarını 'free' atomuna çevir (bayt ölçüsü və offset dəyişmədən)
    for dv_tag in (b"dvvC", b"dvcC"):
        idx = 0
        while True:
            pos = data.find(dv_tag, idx)
            if pos == -1:
                break
            if pos >= 4:
                box_size = struct.unpack(">I", data[pos - 4:pos])[0]
                if 8 <= box_size <= 512 and pos - 4 + box_size <= len(data):
                    data[pos:pos + 4] = b"free"
                    for i in range(pos + 4, pos - 4 + box_size):
                        data[i] = 0
            idx = pos + 4

    # 2. stsd -> hvc1 daxilindəki compressorname sahəsinə standart '\x04hvc1' yaz
    stsd_pos = data.find(b"stsd")
    if stsd_pos != -1:
        hvc1_pos = data.find(b"hvc1", stsd_pos)
        if hvc1_pos != -1 and hvc1_pos + 82 <= len(data):
            comp_offset = (hvc1_pos - 4) + 50
            comp_field = bytearray(32)
            comp_field[0] = 4
            comp_field[1:5] = b"hvc1"
            data[comp_offset:comp_offset + 32] = comp_field

    # 3. FFmpeg / Lavf encoder imzasını neytrallaşdır (TikTok re-encode tetikləməsin deyə)
    lavf_idx = 0
    while True:
        pos = data.find(b"Lavf", lavf_idx)
        if pos == -1:
            break
        end_pos = min(len(data), pos + 16)
        for i in range(pos, end_pos):
            if data[i] == 0:
                break
            data[i] = 0x20
        lavf_idx = pos + 4

    with open(file_path, "wb") as f:
        f.write(data)


@app.api_route("/", methods=["GET", "HEAD"])
def health():
    return {"status": "ok", "engine": "KZMVV RTXFury Remux & Metadata Bypass v5"}


@app.post("/optimize")
async def optimize_video(
    background_tasks: BackgroundTasks,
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

        # Standard rejim seçilibsə və video 4K-dırsa blokla
        if mode == "standard" and max(info["width"], info["height"]) >= 2160:
            cleanup_job(job_dir)
            return JSONResponse(
                status_code=400,
                content={"error": "Bu video 4K-dır! Standard (1080p) rejimdə emal olunmur, 4K paketinə keçin."}
            )

        # RTXFury Əsas Məntiqi: Sıfır Re-Encode (Stream Copy) + Container & Color Metadata Injection
        cmd = [
            "ffmpeg", "-y",
            "-i", input_path,
            "-map", "0:v:0",
            "-c:v", "copy",
        ]

        # Kodekə uyğun Apple/TikTok uyğunluq teqi
        if info["codec_name"] == "hevc":
            cmd += ["-tag:v", "hvc1"]
        elif info["codec_name"] == "h264":
            cmd += ["-tag:v", "avc1"]

        # Audio varsa itkisiz kopyala, yoxdursa səssiz davam et
        if info["has_audio"]:
            cmd += ["-map", "0:a:0", "-c:a", "copy"]
        else:
            cmd += ["-an"]

        # HDR / BT.2020 metadata başlıqlarını konteyner səviyyəsində kilidlə (re-encode etmədən)
        if info["is_hdr"]:
            cmd += [
                "-color_primaries", "bt2020",
                "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-color_range", "tv",
            ]

        # Bütün köhnə redaktor (VN/CapCut) metadatasını sil, timescale-i 60000 et və faststart vur
        cmd += [
            "-map_metadata", "-1",
            "-map_chapters", "-1",
            "-video_track_timescale", "60000",
            "-fflags", "+bitexact",
            "-flags:v", "+bitexact",
            "-flags:a", "+bitexact",
            "-brand", "isom",
            "-movflags", "+faststart",
            final_path
        ]

        run_cmd(cmd)

        # MP4 binary səviyyəsində Dolby Vision strip və Lavf təmizliyi
        apply_rtxfury_atom_patch(final_path, info["is_hdr"])

        # Cavab göndərildikdən sonra /tmp qovluğunu təmizlə
        background_tasks.add_task(cleanup_job, job_dir)

        return FileResponse(
            path=final_path,
            media_type="video/mp4",
            filename=out_filename
        )

    except subprocess.CalledProcessError as e:
        cleanup_job(job_dir)
        return JSONResponse(
            status_code=500,
            content={"error": f"FFmpeg konteyner xətası: {e.stderr[-250:] if e.stderr else str(e)}"}
        )
    except Exception as e:
        cleanup_job(job_dir)
        return JSONResponse(status_code=500, content={"error": str(e)})
