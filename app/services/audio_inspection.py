"""Common audio validation for normal uploads and offline recovery (no network or bot imports)."""
import hashlib
import math
from pathlib import Path
import re

import mutagen

FORMATS = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}


def display_title(original_name: str) -> str:
    """Humanize only the fallback label; never rename the source file or its tags."""
    return re.sub(r"\s+", " ", Path(original_name).stem.replace("_", " ")).strip()[:240]


def inspect_audio(path: Path, original_name: str) -> dict:
    # Parse the actual container, not just its extension or browser MIME claim.
    audio = mutagen.File(path, easy=True)
    if audio is None or not getattr(audio, "info", None):
        raise ValueError("Файл не распознан как аудио")
    duration = float(getattr(audio.info, "length", 0))
    if not math.isfinite(duration) or duration <= 0 or duration > 24 * 3600:
        raise ValueError("Некорректная длительность аудио")
    extension = Path(original_name).suffix.lower()
    module = type(audio).__module__
    expected = {".mp3": ("mp3", "easyid3"), ".wav": ("wave",), ".flac": ("flac",), ".ogg": ("oggvorbis",), ".m4a": ("mp4", "easymp4")}
    if not any(name in module for name in expected[extension]):
        raise ValueError("Расширение файла не соответствует аудиоформату")
    def tag(name):
        values = (audio.tags or {}).get(name, [])
        return str(values[0] if isinstance(values, list) and values else "")[:240]
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"title": tag("title") or display_title(original_name), "artist": tag("artist"),
            "album": tag("album"), "duration": round(duration, 3), "mime": FORMATS[extension],
            "size": path.stat().st_size, "sha256": digest.hexdigest()}
