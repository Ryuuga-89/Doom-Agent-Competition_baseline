"""Lossless per-frame RGB palette coding; palette is derived from public pixels."""
import zlib
import numpy as np


def encode(rgb):
    a = np.frombuffer(rgb, np.uint8).reshape(3, -1).astype(np.uint32)
    colors, indices = np.unique((a[0] << 16) | (a[1] << 8) | a[2], return_inverse=True)
    dtype = 'u1' if len(colors) <= 256 else '<u2'
    raw = len(colors).to_bytes(4, 'little') + colors.astype('<u4').tobytes() + indices.astype(dtype).tobytes()
    return zlib.compress(raw, 6)


def decode(data):
    raw = zlib.decompress(data)
    n = int.from_bytes(raw[:4], 'little')
    colors = np.frombuffer(raw[4:4+n*4], '<u4')
    indices = np.frombuffer(raw[4+n*4:], 'u1' if n <= 256 else '<u2')
    pixels = colors[indices]
    return np.stack((pixels >> 16, (pixels >> 8) & 255, pixels & 255)).astype(np.uint8).tobytes()
