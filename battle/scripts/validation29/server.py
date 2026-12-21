"""Only replace recording, preserving standard engine/controller/profile execution."""
import base64
import hashlib

from vizdoom_battle import container_entry, recording
from codec import encode


class EvidenceRecorder(recording.Recorder):
    def observations(self, frames, initial=False):
        for slot, f in enumerate(frames):
            if f.observation is None:
                continue
            o = f.observation
            self.write('observations', slot=slot, tic=o.tic, initial=initial,
                       measurements=dict(o.measurements),
                       image_sha256=hashlib.sha256(o.image).hexdigest(),
                       rgb_palette_zlib_base64=base64.b64encode(encode(o.image)).decode(),
                       referee={'frags': f.frags, 'deaths': f.deaths})

    def close(self):
        result = super().close()
        result['format'] = 'issue29-rgb-palette-zlib-jsonl-v1'
        return result


if __name__ == '__main__':
    container_entry.Recorder = EvidenceRecorder
    container_entry.main()
