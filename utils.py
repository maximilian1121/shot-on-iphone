import yt_dlp
import os
import time
import subprocess
import numpy as np
from moviepy import (
    VideoFileClip,
    AudioFileClip,
    concatenate_videoclips,
    concatenate_audioclips,
)
from proglog import ProgressBarLogger
from PIL import Image

PROGRESS_LOGS = {}


def get_rms(audio_clip):
    arr = audio_clip.to_soundarray(fps=44100)
    return np.sqrt(np.mean(arr**2))


def db_to_factor(db):
    return 10 ** (db / 20)


def downloadFileIfNotExist():
    url = os.getenv("SONG_URL")
    if not url:
        return

    audio_id = url.split("=")[-1] if "=" in url else "audio"
    file_path = f"working/{audio_id}.wav"

    if os.path.exists(file_path):
        return

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": f"working/{audio_id}.%(ext)s",
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "wav",
            }
        ],
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])


class ThrottledLogger(ProgressBarLogger):
    def __init__(self, job_id):
        super().__init__()
        self.job_id = job_id
        self.last_update = 0
        self.update_interval = 0.5

    def callback(self, **changes):
        curr = time.time()
        if curr - self.last_update < self.update_interval:
            return

        if self.state.get("bars"):
            for bar in self.state["bars"].values():
                if bar["total"] > 0:
                    progress = int((bar["index"] / bar["total"]) * 100)
                    PROGRESS_LOGS[self.job_id] = {
                        "status": "processing",
                        "progress": progress,
                        "log": f"Rendering with {BEST_CODEC}: {progress}%",
                    }
                    self.last_update = curr


def get_best_codec():
    try:
        res = subprocess.getoutput("ffmpeg -encoders")
        if "h264_nvenc" in res:
            return "h264_nvenc", ["-preset", "fast", "-qp", "18"]
        if "h264_videotoolbox" in res:
            return "h264_videotoolbox", ["-realtime", "true", "-q:v", "50"]
    except:
        pass
    return "libx264", ["-preset", "ultrafast", "-crf", "18"]


BEST_CODEC, EXTRA_PARAMS = get_best_codec()


def process_video_drop(v1_path, v2_path, audio_path, drop_time, job_id):
    try:
        working_dir = os.path.join("working", job_id)
        os.makedirs(working_dir, exist_ok=True)
        output_path = os.path.join(working_dir, "final.mp4")

        # 1. Load video 1
        video1 = VideoFileClip(v1_path).with_fps(30)
        v1_dur = video1.duration

        # Slice video 1
        if v1_dur >= drop_time:
            video1_final = video1.subclipped(v1_dur - drop_time, v1_dur)
            audio_start = 0
        else:
            video1_final = video1
            audio_start = drop_time - v1_dur

        # 2. Load video 2 and COVER crop
        video2_raw = VideoFileClip(v2_path).with_fps(30)

        target_w, target_h = video1.size
        src_w, src_h = video2_raw.size

        target_ratio = target_w / target_h
        src_ratio = src_w / src_h

        if src_ratio > target_ratio:
            # crop sides
            new_width = int(src_h * target_ratio)
            x_center = src_w // 2
            video2_cropped = video2_raw.cropped(
                x1=x_center - new_width // 2, x2=x_center + new_width // 2
            )
        else:
            # crop top/bottom
            new_height = int(src_w / target_ratio)
            y_center = src_h // 2
            video2_cropped = video2_raw.cropped(
                y1=y_center - new_height // 2, y2=y_center + new_height // 2
            )

        video2 = video2_cropped.resized((target_w, target_h))

        # 3. Audio
        audio = AudioFileClip(audio_path)

        dur1 = video1_final.duration
        dur2 = video2.duration

        part1_audio = audio.subclipped(audio_start, audio_start + dur1)
        part2_audio = audio.subclipped(audio_start + dur1, audio_start + dur1 + dur2)

        final_audio = concatenate_audioclips([part1_audio, part2_audio])

        # 🔊 RMS ducking for video1
        if video1_final.audio:
            main_rms = get_rms(audio)
            v1_rms = get_rms(video1_final.audio)

            target_rms = main_rms * db_to_factor(-6)

            gain = (target_rms / v1_rms) if v1_rms > 0 else 1.0

            video1_final = video1_final.with_audio(
                video1_final.audio.with_volume_scaled(gain)
            )

        # 4. Combine video
        final_video_only = concatenate_videoclips(
            [video1_final, video2], method="compose"
        )

        final = final_video_only.with_audio(final_audio)

        # 5. Render
        try:
            final.write_videofile(
                output_path,
                fps=30,
                codec=BEST_CODEC,
                audio_codec="aac",
                logger=ThrottledLogger(job_id),
                ffmpeg_params=EXTRA_PARAMS
                + ["-pix_fmt", "yuv420p", "-movflags", "+faststart"],
            )
        except Exception:
            PROGRESS_LOGS[job_id] = {
                "status": "processing",
                "log": "GPU Encoding failed, falling back to CPU...",
            }
            final.write_videofile(
                output_path,
                fps=30,
                codec="libx264",
                audio_codec="aac",
                logger=ThrottledLogger(job_id),
                ffmpeg_params=[
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                ],
            )

        # 6. Thumbnail
        thumb_time = video1_final.duration / 2
        frame_array = video1_final.get_frame(thumb_time)
        Image.fromarray(frame_array).convert("RGB").save(
            os.path.join(working_dir, "thumb.jpg"), "JPEG"
        )

        PROGRESS_LOGS[job_id] = {"status": "complete", "progress": 100}

        # Cleanup
        video1.close()
        video2.close()
        video2_raw.close()
        audio.close()

        if os.path.exists(v1_path):
            os.remove(v1_path)

    except Exception as e:
        PROGRESS_LOGS[job_id] = {"status": "error", "log": str(e)}
