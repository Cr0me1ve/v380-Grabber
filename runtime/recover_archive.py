#!/usr/bin/python3
"""Export verified footage from a completed Motion event under its per-job lock."""
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .clock_guard import ClockGuard
    from .queue_movie import MIN_CLIP_SECONDS
    from .scene_guard import EmptyScene, stats, validate_video
else:
    from clock_guard import ClockGuard
    from queue_movie import MIN_CLIP_SECONDS
    from scene_guard import EmptyScene, stats, validate_video
from PIL import Image


SAMPLE_FPS = 5
OUTPUT_FPS = 15


def encode(source, target, seconds, offset=0, video_filter="fps=15,format=yuv420p"):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", str(offset), "-i", str(source), "-t", str(seconds),
         "-an", "-vf", video_filter, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
         "-threads", "1", "-movflags", "+faststart", str(target)],
        check=True, timeout=max(25, seconds),
    )


def check_clip(path, seconds, guard):
    duration = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        text=True, timeout=10,
    ))
    if not MIN_CLIP_SECONDS - .1 <= duration <= seconds + .1:
        raise ValueError("Invalid clip duration")
    minimum = max(3, int(duration * SAMPLE_FPS) - 2)
    return {"duration": duration, "validator": guard.validate_video(path, minimum),
            "scene": validate_video(path, minimum)}


def confirmed_samples(path, guard):
    frame_size = 640 * 360
    with subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", str(path), "-an", "-vf",
         f"fps={SAMPLE_FPS}:round=up,scale=640:360,format=gray", "-threads", "1", "-f", "rawvideo", "pipe:1"],
        stdout=subprocess.PIPE,
    ) as decoder:
        samples = []
        for raw in iter(lambda: decoder.stdout.read(frame_size), b""):
            if len(raw) != frame_size:
                break
            frame = Image.frombytes("L", (640, 360), raw)
            present, clock, _ = guard.inspect(frame)
            samples.append(clock if present and not stats(frame)["black"] else None)
        if decoder.wait(timeout=10):
            raise RuntimeError("Archive frame scan failed")
    return samples


def usable_ranges(samples):
    """Return half-open sample ranges of visible camera footage with a moving clock."""
    ranges = []
    start = None
    last_clock = None
    changes = 0
    for end, clock in enumerate([*samples, None]):
        if clock is not None:
            if start is None:
                start = end
            if ClockGuard.changed(last_clock, clock):
                changes += 1
                last_clock = clock
        elif start is not None:
            size = end - start
            if size >= MIN_CLIP_SECONDS * SAMPLE_FPS and changes >= min(10, max(2, size // 10)):
                ranges.append((start, end))
            start = last_clock = None
            changes = 0
    return ranges


def recover(source, part, trimmed, seconds, offset):
    encode(source, part, seconds, offset)
    guard = ClockGuard()
    try:
        return check_clip(part, seconds, guard)
    except EmptyScene:
        raise
    except ValueError:
        # A camera drop at either end or in the middle must not discard the entire event.
        ranges = usable_ranges(confirmed_samples(part, guard))
        if not ranges:
            raise
        interval = OUTPUT_FPS // SAMPLE_FPS
        keep = "+".join(f"between(n,{first * interval},{end * interval - 1})" for first, end in ranges)
        encode(part, trimmed, seconds, video_filter=f"select='{keep}',setpts=N/({OUTPUT_FPS}*TB),format=yuv420p")
        report = check_clip(trimmed, seconds, guard)
        trimmed.replace(part)
        return dict(report, trimmed=True)


def main():
    job_id = sys.argv[1]
    source = Path(sys.argv[2]).resolve()
    root = Path("/var/lib/motioneye") / os.environ.get("V380_ARCHIVE_SUBDIR", "camera")
    seconds = int(sys.argv[3]) if len(sys.argv) > 3 else 30
    offset = float(sys.argv[4]) if len(sys.argv) > 4 else 0
    if not 5 <= seconds <= 120 or not math.isfinite(offset) or offset < 0:
        return 2
    if not re.fullmatch("[0-9a-f]{32}", job_id) or not source.is_relative_to(root):
        return 2
    spool = Path("/var/lib/motioneye/.telegram-spool")
    out = spool / (job_id + ".mp4")
    done = spool / (job_id + ".complete")
    part = spool / (job_id + ".archive.part.mp4")
    trimmed = spool / (job_id + ".archive.trimmed.mp4")
    with open(spool / (job_id + ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if done.exists() and out.exists():
            print(done.read_text())
            return 0
        try:
            report = recover(source, part, trimmed, seconds, offset)
        except EmptyScene:
            return 3
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 4
        finally:
            trimmed.unlink(missing_ok=True)
        report["recovered_from_archive"] = str(source.relative_to(root))
        with open(part, "rb") as file:
            os.fsync(file.fileno())
        part.replace(out)
        temp = done.with_suffix(".complete.tmp")
        with open(temp, "w") as file:
            json.dump(report, file)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(done)
        fd = os.open(spool, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
