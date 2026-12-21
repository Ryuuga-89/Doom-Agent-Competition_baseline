"""固定版SF wheelから検証用cfg/WADだけを取得。SFはインストールしない。"""

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile


URL = (
    "https://files.pythonhosted.org/packages/ce/98/"
    "9d68eea509f9a6414164efd9f9a018ffcc6dad56dd8bd434990f19538bac/"
    "sample_factory-2.1.1-py3-none-any.whl"
)
SHA256 = "4acaef95c3790f4328bf839e07631737879f3c6409d22ee6e5d67635db8482a7"
ASSETS = {
    "ssl2.cfg": "f2ad91c6265dcdd3ca16670d895d314b464db429a59a6dd75a3aa08734a7828d",
    "ssl2.wad": "3a3165f3cc3e34ede782e2cb2e986802dba641a19ccf2bb8b65f60065f86a601",
}


def fetch(destination: Path) -> None:
    """検証したアーカイブから明示した2ファイルだけをローカル抽出する。"""
    with urlopen(URL, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Sample Factory wheel SHA-256 mismatch")
    destination.mkdir(parents=True, exist_ok=True)
    with ZipFile(BytesIO(data)) as archive:
        for name, expected in ASSETS.items():
            asset = archive.read(f"sf_examples/vizdoom/doom/scenarios/{name}")
            if hashlib.sha256(asset).hexdigest() != expected:
                raise ValueError(f"{name} SHA-256 mismatch")
            (destination / name).write_bytes(asset)
            print(f"{name}: {len(asset)} bytes SHA-256 {expected}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    fetch(parser.parse_args().destination)
