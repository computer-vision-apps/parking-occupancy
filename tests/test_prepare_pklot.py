"""Tests for PKLot safe archive extraction and leakage-free splitting."""

import json
import tarfile
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.prepare_pklot import build_splits, safe_extract_pklot


class PreparePklotTest(unittest.TestCase):
    def test_safe_extract_rejects_traversal_and_symlinks(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_tar = root / "bad.tar.gz"
            with tarfile.open(bad_tar, "w:gz") as tf:
                info = tarfile.TarInfo("../evil.jpg")
                payload = b"abc"
                info.size = len(payload)
                tf.addfile(info, BytesIO(payload))
            with self.assertRaisesRegex(RuntimeError, "Unsafe tar member path"):
                safe_extract_pklot(bad_tar, root / "out1")

            sym_tar = root / "sym.tar.gz"
            with tarfile.open(sym_tar, "w:gz") as tf:
                info = tarfile.TarInfo("PKLot/link.jpg")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tf.addfile(info)
            with self.assertRaisesRegex(RuntimeError, "Unsupported non-regular tar member"):
                safe_extract_pklot(sym_tar, root / "out2")

    def test_build_splits_separates_days_and_cross_lot(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "PKLot"
            for lot in ("PUCPR", "UFPR04", "UFPR05"):
                for weather in ("Sunny", "Cloudy", "Rainy"):
                    for day in ("2013-01-01", "2013-01-02", "2013-01-03", "2013-01-04"):
                        d = root / lot / weather / day
                        d.mkdir(parents=True, exist_ok=True)
                        (d / f"{day}_10_00.jpg").write_bytes(b"jpg")
                        (d / f"{day}_10_00.xml").write_text("<parking/>", encoding="utf-8")
            out_json = Path(tmp) / "splits.json"
            manifest = build_splits(root, out_json)
            loaded = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(loaded["counts"], manifest["counts"])
            self.assertTrue(all(item["lot"] == "PUCPR" for item in manifest["splits"]["test_cross_lot"]))
            self.assertGreater(manifest["counts"]["train"], 0)
            self.assertGreater(manifest["counts"]["val"], 0)
            self.assertGreater(manifest["counts"]["test_in_domain"], 0)


if __name__ == "__main__":
    unittest.main()
