from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture
def socket_dir():
    # AF_UNIX addresses have a fixed byte limit, including any pytest basetemp path.
    with TemporaryDirectory(prefix="dac-uds-", dir="/tmp") as directory:
        yield Path(directory).resolve()
