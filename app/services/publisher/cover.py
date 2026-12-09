"""使用 FFmpeg 从视频中抽取封面图。"""

import os
import shutil
import subprocess
from typing import Optional

from loguru import logger


def extract_video_cover(
    video_path: str,
    output_path: Optional[str] = None,
    timestamp_sec: float = 1.0,
) -> Optional[str]:
    """
    从本地视频截取单帧 JPEG 封面图。
    若 FFmpeg 不可用或抽帧失败，返回 None，不阻塞主发布流程。
    """
    if not video_path or not os.path.isfile(video_path):
        logger.warning(f"extract_video_cover: video file not found: {video_path}")
        return None

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        logger.warning("extract_video_cover: ffmpeg not found in PATH, skipping cover extraction")
        return None

    if not output_path:
        stem, _ = os.path.splitext(video_path)
        output_path = f"{stem}_cover.jpg"

    for ts in (max(0.0, float(timestamp_sec)), 0.0):
        cmd = [
            ffmpeg_bin,
            "-y",
            "-ss",
            f"{ts:.2f}",
            "-i",
            video_path,
            "-vframes",
            "1",
            "-q:v",
            "2",
            output_path,
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return output_path
        except Exception as exc:
            logger.warning(f"extract_video_cover failed at ts={ts}: {exc}")

    return None
