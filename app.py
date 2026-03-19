import time
import uuid
import dotenv
import os
import json
from flask import (
    Flask,
    render_template,
    request,
    jsonify,
    send_from_directory,
    Response,
)
from werkzeug.utils import secure_filename
from utils import downloadFileIfNotExist, process_video_drop, PROGRESS_LOGS

dotenv.load_dotenv()
downloadFileIfNotExist()

app = Flask(__name__, template_folder="templates")
app.config["TEMPLATES_AUTO_RELOAD"] = True
UPLOAD_FOLDER = "uploads"
WORKING_FOLDER = "working"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


@app.route("/thumb/<job_id>")
def serve_thumb(job_id):
    return send_from_directory(os.path.join(WORKING_FOLDER, job_id), "thumb.jpg")


@app.route("/")
def index():
    videos = []
    if os.path.exists(WORKING_FOLDER):
        for job_id in os.listdir(WORKING_FOLDER):
            if os.path.exists(os.path.join(WORKING_FOLDER, job_id, "final.mp4")):
                videos.append(job_id)
    return render_template("index.html", videos=videos)


@app.route("/events/<job_id>")
def events(job_id):
    def stream():
        last_sent_data = None
        while True:
            if job_id in PROGRESS_LOGS:
                data = PROGRESS_LOGS[job_id]

                if data != last_sent_data:
                    yield f"data: {json.dumps(data)}\n\n"
                    last_sent_data = data.copy()

                if data.get("status") in ["complete", "error"]:
                    break

            time.sleep(0.1)

    return Response(stream(), mimetype="text/event-stream")


@app.route("/watch/<job_id>")
def watch(job_id):
    return render_template("viewer.html", job_id=job_id)


@app.route("/video_file/<job_id>")
def serve_video(job_id):
    return send_from_directory(os.path.join(WORKING_FOLDER, job_id), "final.mp4")


@app.route("/upload", methods=["POST"])
def upload():
    if "vid" not in request.files:
        return jsonify({"error": "No file"}), 400

    file = request.files["vid"]
    job_id = str(uuid.uuid4())[:8]

    filename = secure_filename(file.filename)
    temp_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_{filename}")
    file.save(temp_path)

    song_url = os.getenv("SONG_URL")
    audio_id = song_url.split("=")[-1] if "=" in song_url else "audio"
    audio_path = f"working/{audio_id}.wav"
    drop_time = float(os.getenv("DROP_TIME", 0))

    import threading

    threading.Thread(
        target=process_video_drop,
        args=(temp_path, "./ENDSCREEN.mp4", audio_path, drop_time, job_id),
    ).start()

    return jsonify({"status": "started", "job_id": job_id})


if __name__ == "__main__":
    app.run("0.0.0.0", port=5000, debug=True)
