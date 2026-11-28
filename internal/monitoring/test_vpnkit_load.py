import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
sys.dont_write_bytecode = True
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('vpnkit_load', Path(__file__).resolve().parents[2] / 'agent' / 'monitoring' / 'files' / 'vpnkit-load.py')
load = importlib.util.module_from_spec(spec)
spec.loader.exec_module(load)


class LoadTests(unittest.TestCase):
    def test_snapshot_and_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / 'proc'
            for name, content in {
                'stat': 'cpu  1 2 3 4\n',
                'meminfo': 'MemTotal: 100 kB\nMemAvailable: 40 kB\nSwapTotal: 20 kB\nSwapFree: 10 kB\n',
                'net/dev': 'header\nheader\n eth0: 11 0 0 0 0 0 0 0 22 0 0 0 0 0 0 0\n',
                'sys/net/netfilter/nf_conntrack_count': '17\n',
                'sys/net/netfilter/nf_conntrack_max': '200\n',
            }.items():
                path = proc / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            load.PROC, load.STATE, load.OUTPUT = proc, root / 'missing', root / 'out'
            load.OUTPUT.mkdir()
            old = load.OUTPUT / ((dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=15)).isoformat() + '.jsonl')
            old.write_text('old')
            with patch.object(load.subprocess, 'check_output', return_value='[{"dev": "sbtun"}]'):
                load.main()
            sample = json.loads(next(load.OUTPUT.glob('*.jsonl')).read_text())
            self.assertFalse(old.exists())
            self.assertEqual(sample['cpu_ticks'], [1, 2, 3, 4])
            self.assertEqual(sample['memory_kib']['MemAvailable'], 40)
            self.assertEqual(sample['conntrack'], {'count': 17, 'max': 200})
            self.assertEqual(sample['interfaces']['eth0'], {'rx_bytes': 11, 'tx_bytes': 22})
            self.assertEqual(sample['cascade'], 'sbtun')


if __name__ == '__main__':
    unittest.main()
