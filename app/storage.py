"""Almacenamiento de fotos de habitaciones en disco.

Es la única parte que conoce dónde viven los archivos: para pasar a S3/Cloudinary solo hay que
reemplazar `save_image` y `delete_image` (la BD guarda una URL relativa o absoluta).
"""
import uuid
from pathlib import Path

from .config import settings

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
UPLOAD_URL_PREFIX = "/uploads"


def uploads_root() -> Path:
    root = Path(settings.UPLOADS_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def detect_extension(data: bytes) -> str | None:
    """Tipo real de la imagen según sus primeros bytes (no confía en el nombre ni en el MIME)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def save_image(data: bytes, extension: str, folder: str) -> str:
    """Guarda la imagen y devuelve su URL relativa (p. ej. /uploads/habitaciones/3/abc.jpg)."""
    target_dir = uploads_root() / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{extension}"
    (target_dir / name).write_bytes(data)
    return f"{UPLOAD_URL_PREFIX}/{folder}/{name}"


def delete_image(url: str) -> None:
    """Borra un archivo guardado por save_image; ignora URLs externas o inexistentes."""
    if not url.startswith(UPLOAD_URL_PREFIX + "/"):
        return
    path = (uploads_root() / url[len(UPLOAD_URL_PREFIX) + 1 :]).resolve()
    if uploads_root() in path.parents and path.is_file():
        path.unlink()
