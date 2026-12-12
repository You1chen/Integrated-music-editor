"""Bounded image loading and encoding for embedded album artwork."""
from __future__ import annotations

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PyQt6.QtGui import QImage, QImageReader, QImageWriter

MAX_SOURCE_BYTES = 128 * 1024 * 1024
MAX_COVER_EDGE = 2048
MAX_EMBEDDED_BYTES = 8 * 1024 * 1024


def read_cover_image(source, max_edge: int = MAX_COVER_EDGE) -> QImage | None:
    """Read path or encoded bytes without allocating the full-resolution raster."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
        if not data or len(data) > MAX_SOURCE_BYTES:
            return None
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
            return None
        reader = QImageReader(buffer)
    else:
        reader = QImageReader(str(source))
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0:
        return None
    if max(size.width(), size.height()) > max_edge:
        reader.setScaledSize(size.scaled(max_edge, max_edge, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    return image if not image.isNull() else None


def encode_cover_image(image: QImage) -> tuple[bytes, str]:
    """Create a compact cover payload with a strict upper bound."""
    if image.isNull():
        raise ValueError("封面图片为空")
    if max(image.width(), image.height()) > MAX_COVER_EDGE:
        image = image.scaled(MAX_COVER_EDGE, MAX_COVER_EDGE,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    # Alpha must survive through the threshold: transparent art commonly has
    # an enormous PNG representation, while JPEG encoding necessarily flattens it.
    if image.hasAlphaChannel():
        png = _write(image, "PNG")
        if len(png) <= MAX_EMBEDDED_BYTES:
            return png, "image/png"

    if image.hasAlphaChannel():
        white = QImage(image.size(), QImage.Format.Format_RGB32)
        white.fill(0xFFFFFFFF)
        from PyQt6.QtGui import QPainter
        painter = QPainter(white)
        painter.drawImage(0, 0, image)
        painter.end()
        image = white
    rgb = image.convertToFormat(QImage.Format.Format_RGB32)
    for quality in (88, 78, 68, 58):
        data = _write(rgb, "JPEG", quality)
        if len(data) <= MAX_EMBEDDED_BYTES:
            return data, "image/jpeg"
    # Very noisy images can remain large after JPEG compression; downscale them.
    size = image.size()
    while max(size.width(), size.height()) > 256:
        size.scale(max(256, size.width() * 3 // 4), max(256, size.height() * 3 // 4),
                   Qt.AspectRatioMode.KeepAspectRatio)
        reduced = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        rgb_reduced = reduced.convertToFormat(QImage.Format.Format_RGB32)
        for quality in (72, 62, 52):
            data = _write(rgb_reduced, "JPEG", quality)
            if len(data) <= MAX_EMBEDDED_BYTES:
                return data, "image/jpeg"
        image = reduced
    raise ValueError("压缩后的封面仍超过 8 MB，请选择较小的图片")


def _write(image: QImage, fmt: str, quality: int = -1) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(buffer.errorString())
    writer = QImageWriter(buffer, fmt.encode("ascii"))
    if quality >= 0:
        writer.setQuality(quality)
    if not writer.write(image):
        raise OSError(writer.errorString())
    buffer.close()
    return bytes(data)
