"""Package a standard Sample Factory doom_duel checkpoint for the competition."""

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
TRAINING_SOURCE = HERE.parents[1] / "src" / "vizdoom_training"
ZIP_LIMIT = 100 * 1024**2
EXPANDED_LIMIT = 1024**3


_DUEL_CONTRACT = (
    ("res_w", 128),
    ("res_h", 72),
    ("pixel_format", "CHW"),
    ("wide_aspect_ratio", False),
    ("env_frameskip", 4),
)


def make_submission(config: Path, checkpoint: Path, output: Path) -> None:
    config_bytes = config.read_bytes()
    settings = json.loads(config_bytes)
    if not isinstance(settings, dict) or settings.get("env") != "doom_duel":
        raise ValueError("config.json must describe a doom_duel checkpoint")
    for field, expected in _DUEL_CONTRACT:
        actual = settings.get(field)
        if type(actual) is not type(expected) or actual != expected:
            raise ValueError(f"competition requires standard doom_duel {field}={expected!r}")
    framestack = settings.get("env_framestack", 1)
    if type(framestack) is not int or framestack != 1:
        raise ValueError("competition requires standard doom_duel env_framestack=1")

    sources = {
        "agent.py": HERE / "agent.py",
        "requirements.txt": HERE / "requirements.txt",
        "model/checkpoint.pth": checkpoint,
        "vizdoom_training/__init__.py": TRAINING_SOURCE / "__init__.py",
        "vizdoom_training/sf_adapter.py": TRAINING_SOURCE / "sf_adapter.py",
        "vizdoom_training/sf_policy.py": TRAINING_SOURCE / "sf_policy.py",
    }
    for source in sources.values():
        if not source.is_file():
            raise ValueError(f"expected a file: {source}")
    if len(config_bytes) + sum(source.stat().st_size for source in sources.values()) > EXPANDED_LIMIT:
        raise ValueError("submission exceeds 1 GiB expanded")

    stream = output.open("xb")
    try:
        with stream:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                archive.writestr("model/config.json", config_bytes)
                for name, source in sources.items():
                    archive.write(source, arcname=name)
                if sum(entry.file_size for entry in archive.infolist()) > EXPANDED_LIMIT:
                    raise ValueError("submission exceeds 1 GiB expanded")
            if stream.tell() > ZIP_LIMIT:
                raise ValueError("ZIP exceeds 100 MiB")
    except BaseException:
        output.unlink()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="training run's config.json")
    parser.add_argument("--checkpoint", type=Path, required=True, help="selected Sample Factory .pth file")
    parser.add_argument("--output", type=Path, required=True, help="path to a new submission ZIP")
    args = parser.parse_args()
    try:
        make_submission(args.config, args.checkpoint, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(args.output)


if __name__ == "__main__":
    main()
