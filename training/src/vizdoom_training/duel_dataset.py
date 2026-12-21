"""A compact, NumPy-only archive of standard doom_duel demonstrations."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np


_FORMAT_VERSION = 1
_ARRAYS = {
    "obs": ((3, 72, 128), np.uint8),
    "measurements": ((23,), np.float32),
    "actions": ((7,), np.uint8),
    "slot": ((), np.uint8),
    "episode_id": ((), np.int64),
    "step": ((), np.int64),
    "terminated": ((), np.bool_),
    "truncated": ((), np.bool_),
    "episode_end": ((), np.bool_),
}


@dataclass(frozen=True)
class DuelDataset:
    arrays: dict[str, np.ndarray]
    metadata: dict[str, object]

    def __post_init__(self) -> None:
        if self.metadata.get("format_version") != _FORMAT_VERSION:
            raise ValueError("unsupported doom_duel dataset version")
        if self.arrays.keys() != _ARRAYS.keys():
            raise ValueError("unexpected doom_duel dataset fields")
        size = self.arrays["episode_id"].size
        for name, (shape, dtype) in _ARRAYS.items():
            array = self.arrays[name]
            if array.shape != (size, *shape) or array.dtype != dtype:
                raise ValueError(f"unexpected shape or dtype for {name}")

    @classmethod
    def allocate(cls, size: int, metadata: dict[str, object]) -> "DuelDataset":
        arrays = {
            name: np.zeros((size, *shape), dtype=dtype)
            for name, (shape, dtype) in _ARRAYS.items()
        }
        return cls(arrays, dict(metadata, format_version=_FORMAT_VERSION))

    def save(self, path: Path) -> None:
        """Publish the completed archive and fail if the destination already exists."""
        with NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", delete_on_close=False
        ) as staging:
            np.savez_compressed(staging, metadata=json.dumps(self.metadata), **self.arrays)
            staging.close()
            # Both names are on the same filesystem. Hard linking never replaces the destination.
            os.link(staging.name, path)

    @classmethod
    def load(cls, path: Path) -> "DuelDataset":
        with np.load(path, allow_pickle=False) as archive:
            metadata = json.loads(archive["metadata"].item())
            arrays = {name: archive[name] for name in archive.files if name != "metadata"}
        return cls(arrays, metadata)
