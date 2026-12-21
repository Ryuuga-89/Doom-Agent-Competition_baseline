"""Convert authenticated browser input and encode the latest public observation."""

import time
from io import BytesIO
from struct import pack

from PIL import Image
from vizdoom_battle.human_input import HumanInput, HumanInputController


class HumanController(HumanInputController):
    def __init__(self):
        super().__init__()
        self.input_seq = 0

    def receive(self, state: dict):
        self.apply_input(HumanInput(seq=self.input_seq, sent_ns=time.monotonic_ns(), **state))
        self.input_seq += 1

    def neutralize(self):
        with self.lock:
            self._clear_input()
            self.last_input_at = None

    def deadline(self):
        with self.lock:
            self._check_input_deadline(time.monotonic_ns())

    def take_frame(self):
        with self.lock:
            frame, self.frame = self.frame, None
            io = self.io
        return (frame, io) if frame is not None else None


def encode_frame(item) -> bytes:
    frame, io = item
    image = io.observation.image
    plane = image.width * image.height
    channels = [Image.frombytes("L", (image.width, image.height), frame.image[i:i + plane])
                for i in range(0, 3 * plane, plane)]
    with BytesIO() as output:
        Image.merge("RGB", channels).save(output, "JPEG", quality=80)
        if output.tell() > 256 * 1024:
            raise ValueError("JPEG exceeds limit")
        return pack("!Q", frame.tic) + output.getvalue()
