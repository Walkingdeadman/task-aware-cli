import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments.handoff import verify


class HandoffTests(unittest.TestCase):
    def test_recorded_paths_and_outage_writes(self):
        run = subprocess.run([sys.executable, "-I", "-B", str(Path(verify.__file__).resolve())],
                             capture_output=True, text=True, check=True, timeout=15)
        self.assertIn("Total correct 47 / 216", run.stdout)
        self.assertIn("'calls': 468", run.stdout)
        self.assertIn("'prefill': 23224", run.stdout)
        self.assertIn("'outage_writes': 18", run.stdout)
        self.assertIn("'outage_wrong_team': 9", run.stdout)
        self.assertIn("C33 -> C32 retained 2 of 7", run.stdout)

    def test_partial_and_duplicate_evidence_fail_even_with_updated_checksum(self):
        rows = (verify.ROOT / "records.csv").read_bytes().splitlines(keepends=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cases.csv").write_bytes((verify.ROOT / "cases.csv").read_bytes())
            with patch.object(verify, "ROOT", root):
                for altered in (rows[:-1], rows + [rows[1]]):
                    data = b"".join(altered)
                    (root / "records.csv").write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "checksum"):
                        verify.main()
                    with patch.dict(verify.DIGESTS, {"records.csv": hashlib.sha256(data).hexdigest()}):
                        with self.assertRaises(ValueError):
                            verify.main()
