"""Unit tests for PKLot XML and JSON bay layout import/export."""

import json
import unittest

from backend.layouts import LayoutError, export_json_layout, parse_json_layout, parse_pklot_xml
from backend.vision import Space

SAMPLE_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<parking id="UFPR04">
  <space id="1" occupied="0">
    <rotatedRect>
      <center x="200" y="200" />
      <size w="100" h="60" />
      <angle d="0" />
    </rotatedRect>
    <contour>
      <point x="150" y="170" />
      <point x="250" y="170" />
      <point x="250" y="230" />
      <point x="150" y="230" />
    </contour>
  </space>
  <space id="2" occupied="1">
    <rotatedRect>
      <center x="400" y="200" />
      <size w="100" h="60" />
      <angle d="0" />
    </rotatedRect>
  </space>
  <space id="3">
    <contour>
      <point x="600" y="170" />
      <point x="700" y="170" />
      <point x="700" y="230" />
      <point x="600" y="230" />
    </contour>
  </space>
</parking>
"""


class LayoutTest(unittest.TestCase):
    def test_parse_pklot_xml_contour_and_rotated_rect_fallback(self):
        spaces, labels = parse_pklot_xml(SAMPLE_XML, 1280, 720, require_labels=False)
        self.assertEqual([s.spaceId for s in spaces], ["S001", "S002", "S003"])
        self.assertEqual(labels, ["FREE", "OCCUPIED", None])
        labeled_spaces, labeled = parse_pklot_xml(SAMPLE_XML, 1280, 720, require_labels=True)
        self.assertEqual([s.spaceId for s in labeled_spaces], ["S001", "S002"])
        self.assertEqual(labeled, ["FREE", "OCCUPIED"])

        overlap_xml = b"""<parking>
          <space id="1" occupied="0"><contour><point x="100" y="100"/><point x="210" y="100"/><point x="210" y="200"/><point x="100" y="200"/></contour></space>
          <space id="2" occupied="1"><contour><point x="195" y="100"/><point x="300" y="100"/><point x="300" y="200"/><point x="195" y="200"/></contour></space>
        </parking>"""
        disjoint, _ = parse_pklot_xml(overlap_xml, 1280, 720, make_disjoint=True)
        self.assertEqual(len(disjoint), 2)

    def test_reject_unsafe_or_malformed_xml(self):
        xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><parking/>'
        with self.assertRaisesRegex(LayoutError, "invalid_xml"):
            parse_pklot_xml(xxe, 1280, 720)
        with self.assertRaisesRegex(LayoutError, "layout_too_large"):
            parse_pklot_xml(b"x" * (1024 * 1024 + 1), 1280, 720)
        with self.assertRaisesRegex(LayoutError, "invalid_dimensions"):
            parse_pklot_xml(SAMPLE_XML, 0, 720)
        with self.assertRaisesRegex(LayoutError, "empty_layout"):
            parse_pklot_xml(b"<parking></parking>", 1280, 720)

    def test_json_layout_roundtrip_and_validation(self):
        spaces, _ = parse_pklot_xml(SAMPLE_XML, 1280, 720, require_labels=True)
        exported = export_json_layout(spaces, source_id="ufpr04")
        raw = json.dumps(exported).encode("utf-8")
        restored = parse_json_layout(raw, 1280, 720)
        self.assertEqual([s.model_dump() for s in restored], [s.model_dump() for s in spaces])
        with self.assertRaisesRegex(LayoutError, "invalid_json"):
            parse_json_layout(b"{not-json", 1280, 720)
        with self.assertRaisesRegex(LayoutError, "invalid_layout"):
            parse_json_layout(b'{"spaces": []}', 1280, 720)
        with self.assertRaisesRegex(LayoutError, "layout_too_large"):
            parse_json_layout(b"x" * (1024 * 1024 + 1), 1280, 720)
        # Verify Space model equality check works cleanly.
        self.assertIsInstance(restored[0], Space)


if __name__ == "__main__":
    unittest.main()
