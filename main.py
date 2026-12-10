import os
import json
import subprocess
import uuid
from flask import Flask, request, jsonify, send_file, render_template

app = Flask(__name__)

UPLOAD_FOLDER = "uploads"
OUTPUT_FOLDER = "outputs"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

# TikTok üçün limitlər
MAX_WIDTH = 1080
MAX_HEIGHT = 1920
FPS = 60

def get_video_info(path):
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_format", path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    data = json.loads(result.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise Exception("Video stream tapılmadı")

    return {
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "codec": video.get("codec_name", ""),
        "fps": eval(video.get("avg_frame_rate", "30/1")),
        "color_primaries": video.get("color_primaries", ""),
        "color_transfer": video.get("color_transfer", ""),
        "color_space": video.get("color_space", ""),
        "pix_fmt": video.get("pix_fmt", ""),
    }

def is_real_hdr(info):
    # Yalnız əsl HDR-i HDR kimi saxlayırıq
    transfer = info["color_transfer"]
    primaries = info["color_primaries"]
    return transfer in ["smpte2084", "arib-std-b67"] and primaries == "bt2020"

def build_cmd(input_path, output_path, info):
    hdr = is_real_hdr(info)

    # 1. Ölçü: həmişə 9:16, 1080x1920
    # 4K istəyirsənsə buranı 2160x3840 elə
    target_w, target_h = 1080, 1920

    if hdr:
        # --- ƏSL HDR YOLU ---
        # Rənglərə toxunmuruq, eq= YOXDUR
        vf = f"scale={target_w}:{target_h}:flags=lanczos,fps={FPS},format=yuv420p10le"

        return [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", vf,
            "-c:v", "libx265",
            "-preset", "medium",  # ultrafast YOX
            "-profile:v", "main10",
            "-crf", "18",
            "-maxrate", "35000k",
            "-bufsize", "70000k",
            "-pix_fmt", "yuv420p10le",
            # Mənbənin öz rəngini saxla, zorla dəyişmə
            "-color_primaries", info["color_primaries"],
            "-color_trc", info["color_transfer"],
            "-colorspace", info["color_space"] if info["color_space"] else "bt2020nc",
            "-g", "120", "-keyint_min", "120", "-sc_threshold", "0",
            "-r", str(FPS), "-vsync", "cfr",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            "-tag:v", "hvc1",
            output_path
        ]
    else:
        # --- SDR YOLU - ən stabil TikTok formatı ---
        vf = f"scale={target_w}:{target_h}:flags=lanczos,fps={FPS},format=yuv420p"

        return [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", vf,
            "-c:v", "libx264",
            "-preset", "slow", # keyfiyyət üçün slow
            "-profile:v", "high",
            "-level:v", "5.1",
            "-crf", "18",
            "-maxrate", "25000k",
            "-bufsize", "50000k",
            "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-colorspace", "bt709",
            "-g", "120", "-keyint_min", "120", "-sc_threshold", "0",
            "-r", str(FPS), "-vsync", "cfr",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            output_path
        ]

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/upload", methods=["POST"])
def upload():
    if "video" not in request.files:
        return jsonify({"error": "Video faylı yoxdur"}), 400

    file = request.files["video"]
    if file.filename == "":
        return jsonify({"error": "Fayl seçilməyib"}), 400

    uid = str(uuid.uuid4())[:8]
    input_path = os.path.join(UPLOAD_FOLDER, f"{uid}_{file.filename}")
    output_path = os.path.join(OUTPUT_FOLDER, f"{uid}_tiktok_ready.mp4")
    file.save(input_path)

    try:
        info = get_video_info(input_path)
        print(f"INFO: {info} | HDR: {is_real_hdr(info)}")

        cmd = build_cmd(input_path, output_path, info)
        result = subprocess.run(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            print(result.stderr)
            return jsonify({"error": "FFmpeg xətası", "details": result.stderr[-2000:]}), 500

        return jsonify({
            "success": True,
            "is_hdr": is_real_hdr(info),
            "download_url": f"/download/{uid}_tiktok_ready.mp4",
            "info": info
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/download/<filename>")
def download(filename):
    path = os.path.join(OUTPUT_FOLDER, filename)
    return send_file(path, as_attachment=True)

if __name__ == "__main__":
    # Render / Railway üçün
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
