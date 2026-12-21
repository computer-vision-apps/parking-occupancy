"""Tests for bounded media uploads and PKLot XML / JSON bay layout import/export."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from fastapi.testclient import TestClient

from backend.app import app, local_database
from tools.evaluate import synthetic_classical_adapter
from tools.fixture import ACCEPTANCE, ROOT, build_clip

DATA = ROOT / ".parking"
BASE = "/api/v1/lots/demo"


class UploadAndLayoutApiTest(unittest.TestCase):
    def _client_ctx(self, folder: Path):
        info = build_clip(ACCEPTANCE, folder)
        cat = folder / "catalog.json"
        cat.write_text(json.dumps({"sources": [info]}), encoding="utf-8")
        uploads_dir = folder / "uploads"
        profile = "test-up-" + uuid4().hex[:16]
        env = patch.dict(os.environ, {"CV04_PROFILE": profile, "PARKING_CATALOG": str(cat)})
        env.start()
        self.addCleanup(env.stop)
        db = local_database()
        self.addCleanup(db.unlink, missing_ok=True)
        up_patch = patch("backend.app.UPLOADS", uploads_dir)
        up_patch.start()
        self.addCleanup(up_patch.stop)
        return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    def test_upload_photo_video_timelapse_and_reject_bad_inputs(self):
        img = np.full((180, 320, 3), 110, dtype=np.uint8)
        png_bytes = cv2.imencode(".png", img)[1].tobytes()
        jpg_bytes = cv2.imencode(".jpg", img)[1].tobytes()

        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            with self._client_ctx(folder) as client:
                # 1. Single photo upload (ignoring client path traversal filename).
                resp = client.post(
                    BASE + "/uploads",
                    files=[("files", ("../../evil.png", png_bytes, "image/png"))],
                )
                self.assertEqual(resp.status_code, 201, resp.text)
                photo = resp.json()["source"]
                self.assertEqual((photo["kind"], photo["width"], photo["height"], photo["frames"]), ("image", 320, 180, 1))
                self.assertTrue(photo["id"].startswith("upload-"))
                self.assertEqual(client.get(BASE + f"/frame?sourceId={photo['id']}&frame=0").status_code, 200)

                # 2. Import PKLot XML layout for the uploaded photo, save calibration, and export JSON.
                xml = b"""<parking>
                  <space id="1" occupied="0"><contour><point x="20" y="20"/><point x="120" y="20"/><point x="120" y="140"/><point x="20" y="140"/></contour></space>
                  <space id="2" occupied="1"><contour><point x="160" y="20"/><point x="260" y="20"/><point x="260" y="140"/><point x="160" y="140"/></contour></space>
                </parking>"""
                imp = client.post(
                    BASE + "/layouts/import",
                    json={"sourceId": photo["id"], "format": "pklot_xml", "content": xml.decode()},
                )
                self.assertEqual(imp.status_code, 200, imp.text)
                spaces = imp.json()["spaces"]
                self.assertEqual([s["spaceId"] for s in spaces], ["S001", "S002"])
                save_res = client.post(
                    BASE + "/spaces",
                    json={"sourceId": photo["id"], "expectedVersion": 0, "spaces": spaces},
                )
                self.assertEqual(save_res.status_code, 200)
                exp = client.get(BASE + f"/layouts/export?sourceId={photo['id']}")
                self.assertEqual(exp.status_code, 200)
                self.assertIn("attachment; filename=", exp.headers.get("content-disposition", ""))
                # Re-import exported JSON layout.
                reimp = client.post(
                    BASE + "/layouts/import",
                    json={"sourceId": photo["id"], "format": "json", "content": exp.text},
                )
                self.assertEqual(reimp.status_code, 200)
                self.assertEqual(len(reimp.json()["spaces"]), 2)

                # 3. Short MP4 video upload using converted fixture MP4.
                mp4_bytes = (folder / f"{ACCEPTANCE.id}.mp4").read_bytes()
                vid_resp = client.post(
                    BASE + "/uploads",
                    files=[("files", ("lot.mp4", mp4_bytes, "video/mp4"))],
                )
                self.assertEqual(vid_resp.status_code, 201, vid_resp.text)
                vid = vid_resp.json()["source"]
                self.assertEqual((vid["kind"], vid["frames"]), ("video", 45))

                # 4. Time-lapse upload of 3 matching images + run through pipeline.
                tl_resp = client.post(
                    BASE + "/uploads",
                    files=[
                        ("files", ("f1.png", png_bytes, "image/png")),
                        ("files", ("f2.jpg", jpg_bytes, "image/jpeg")),
                        ("files", ("f3.png", png_bytes, "image/png")),
                    ],
                )
                self.assertEqual(tl_resp.status_code, 201, tl_resp.text)
                tl = tl_resp.json()["source"]
                self.assertEqual((tl["kind"], tl["frames"]), ("timelapse", 3))
                self.assertEqual(client.get(BASE + f"/frame?sourceId={tl['id']}&frame=2").status_code, 200)
                client.post(BASE + "/spaces", json={"sourceId": tl["id"], "expectedVersion": 0, "spaces": spaces})
                adapter = synthetic_classical_adapter()
                app.state.models.register(adapter)
                run = client.post(
                    BASE + "/runs",
                    json={"sourceId": tl["id"], "configVersion": 1, "modelVersion": adapter.model_id},
                )
                self.assertEqual(run.status_code, 200)

                # 5. Reject non-multipart on /uploads, unsupported magic bytes, and invalid XML.
                self.assertEqual(
                    client.post(BASE + "/uploads", json={"bad": 1}).status_code,
                    415,
                )
                self.assertEqual(
                    client.post(BASE + "/uploads", files=[("files", ("bad.bin", b"not-an-image", "application/octet-stream"))]).status_code,
                    415,
                )
                self.assertEqual(
                    client.post(BASE + "/layouts/import", json={"sourceId": photo["id"], "format": "pklot_xml", "content": "<bad"}).status_code,
                    422,
                )


if __name__ == "__main__":
    unittest.main()
