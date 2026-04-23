from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path


def build_slideshow_video(image_paths: list[Path], out_mp4: Path, total_seconds: float = 10.0) -> Path:
    if len(image_paths) < 2 or len(image_paths) > 6:
        raise ValueError("slideshow requires between 2 and 6 images")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    per = float(total_seconds) / len(image_paths)
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw)
        segments: list[Path] = []
        for i, src in enumerate(image_paths):
            seg = td / f"seg_{i}.mp4"
            vf = "scale=1080:1350:force_original_aspect_ratio=decrease,pad=1080:1350:(ow-iw)/2:(oh-ih)/2"
            cmd = [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(src),
                "-c:v",
                "libx264",
                "-t",
                f"{per:.3f}",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                vf,
                str(seg),
            ]
            p = subprocess.run(cmd, check=False, capture_output=True, text=True)
            if p.returncode != 0:
                raise RuntimeError(
                    "ffmpeg failed while building a slideshow segment. "
                    "Ensure ffmpeg is installed and on PATH.\n"
                    + (p.stderr or p.stdout or "")
                )
            segments.append(seg)
        list_file = td / "concat.txt"
        lines = []
        for seg in segments:
            p = seg.resolve().as_posix().replace("'", r"'\''")
            lines.append(f"file '{p}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd2 = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            str(out_mp4),
        ]
        p2 = subprocess.run(cmd2, check=False, capture_output=True, text=True)
        if p2.returncode != 0:
            raise RuntimeError(
                "ffmpeg failed while concatenating slideshow segments.\n"
                + (p2.stderr or p2.stdout or "")
            )
    return out_mp4
