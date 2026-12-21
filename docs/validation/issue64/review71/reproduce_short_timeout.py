"""Negative control: restore effective 15s WS idle timeout on both real NGINX hops.

Expected outcome is detection of a closed/reconnected WSS during the >=25s READY
wait. This test-only injection does not edit production files or Human images.
"""
import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
from time import monotonic

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('waiting_regression', ROOT / 'ingress/scripts/validate_waiting.py')
waiting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(waiting)
from vizdoom_ingress import config


async def run(args):
    config.WEBSOCKET_READ_SECONDS = 15
    browser_class = waiting.Browser
    detected = {}
    class ProbeBrowser(browser_class):
        async def ready_sample(self):
            try:
                return await super().ready_sample()
            except Exception:
                sample = await self.command('sample')
                if sample['closes'] and sample['frames'] == 0:
                    detected.update(sample)
                raise
    waiting.Browser = ProbeBrowser
    mark = monotonic()
    try:
        await waiting.main(argparse.Namespace(image=args.image, wait_seconds=26., output=args.output.with_suffix('.raw.json')))
    except Exception as error:
        elapsed = monotonic() - mark
        assert detected and 12 < elapsed < 35, 'negative control did not detect the expected WSS timeout'
        report = {'status': 'PASS_EXPECTED_FAILURE', 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
            'both_hops_ws_read_seconds': 15, 'failure_type': type(error).__name__,
            'elapsed_including_setup_cleanup_seconds': round(elapsed, 3), 'browser_at_detection': detected,
            'cleanup': json.loads(args.output.with_suffix('.raw.json').read_text())['cleanup']}
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print('PASS: 15s negative control detected WSS loss before 26s READY wait completed')
    else:
        raise AssertionError('15s negative control unexpectedly survived READY wait')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='vizdoom-human-agent:issue63')
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(run(parser.parse_args()))
