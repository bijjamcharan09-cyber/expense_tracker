"""Secure filesystem storage and validation for user profile pictures (avatars).
Never stores Base64 in the database and enforces strict magic-byte, size, and path checks.
"""
import io
import os
import tempfile
from pathlib import Path
from flask import current_app, has_app_context

ALLOWED_IMAGE_SIGNATURES = {
    "png": ("image/png", ".png"),
    "jpg": ("image/jpeg", ".jpg"),
    "webp": ("image/webp", ".webp"),
}
MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB


class AvatarValidationError(ValueError):
    """Raised when an uploaded profile picture fails validation."""


def get_avatar_dir() -> Path:
    """Resolve the avatar upload directory without touching production data during tests."""
    if has_app_context():
        configured = current_app.config.get("AVATAR_DIR")
        if configured:
            p = Path(configured)
            p.mkdir(parents=True, exist_ok=True)
            return p
        if current_app.config.get("TESTING", False):
            db_path = current_app.config.get("DATABASE") or current_app.config.get("DATABASE_PATH")
            if db_path and str(db_path) != ":memory:":
                p = Path(db_path).resolve().parent / "avatars"
                p.mkdir(parents=True, exist_ok=True)
                return p
        base = Path(current_app.root_path).parent
    else:
        base = Path(__file__).resolve().parent.parent.parent
    p = base / "uploads" / "avatars"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _detect_image_type(raw_bytes: bytes) -> str | None:
    """Inspect magic bytes (and PIL when installed) to verify a real PNG, JPEG, or WEBP image."""
    if not raw_bytes or len(raw_bytes) < 12:
        return None

    detected = None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "png"
    elif raw_bytes.startswith(b"\xff\xd8\xff"):
        detected = "jpg"
    elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        detected = "webp"

    if detected is None:
        return None

    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
        if width <= 0 or height <= 0 or width > 8000 or height > 8000:
            return None
        fmt_map = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}
        if fmt_map.get(fmt) != detected:
            return None
    except ImportError:
        pass
    except Exception:
        return None

    return detected


def get_user_avatar_info(user_id: int) -> dict | None:
    """Return path, mimetype, and mtime for a user's stored avatar, or None if not set."""
    if not user_id:
        return None
    avatar_dir = get_avatar_dir()
    prefix = f"user_{int(user_id)}."
    for key, (mimetype, ext) in ALLOWED_IMAGE_SIGNATURES.items():
        candidate = avatar_dir / f"{prefix}{key}"
        if candidate.is_file():
            stat = candidate.stat()
            return {
                "path": candidate,
                "mimetype": mimetype,
                "ext": ext,
                "mtime": int(stat.st_mtime),
            }
    return None


def remove_user_avatar(user_id: int) -> bool:
    """Delete any stored avatar files belonging to the specified user."""
    if not user_id:
        return False
    avatar_dir = get_avatar_dir()
    removed = False
    for key in ALLOWED_IMAGE_SIGNATURES:
        candidate = avatar_dir / f"user_{int(user_id)}.{key}"
        if candidate.is_file():
            candidate.unlink()
            removed = True
    return removed


def save_user_avatar(user_id: int, file_storage) -> dict:
    """Validate and atomically store an uploaded profile picture for user_id."""
    if not user_id:
        raise AvatarValidationError("Invalid user account.")
    if file_storage is None or not getattr(file_storage, "filename", ""):
        raise AvatarValidationError("Please choose an image file to upload.")

    raw_bytes = file_storage.read(MAX_AVATAR_BYTES + 1)
    if not raw_bytes:
        raise AvatarValidationError("Uploaded image file is empty.")
    if len(raw_bytes) > MAX_AVATAR_BYTES:
        raise AvatarValidationError("Profile picture must be 2 MB or smaller.")

    img_type = _detect_image_type(raw_bytes)
    if img_type is None:
        raise AvatarValidationError("Unsupported or invalid image. Please upload a valid PNG, JPG, or WEBP image.")

    avatar_dir = get_avatar_dir()
    mimetype, ext = ALLOWED_IMAGE_SIGNATURES[img_type]
    target_path = (avatar_dir / f"user_{int(user_id)}.{img_type}").resolve()
    if target_path.parent != avatar_dir.resolve():
        raise AvatarValidationError("Invalid storage path.")

    # Write atomically to a temp file in the same directory before replacing
    fd, tmp_name = tempfile.mkstemp(prefix=f"tmp_avatar_{int(user_id)}_", suffix=ext, dir=str(avatar_dir))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw_bytes)
        remove_user_avatar(user_id)
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    stat = target_path.stat()
    return {
        "path": target_path,
        "mimetype": mimetype,
        "ext": ext,
        "mtime": int(stat.st_mtime),
    }
