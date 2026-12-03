from __future__ import annotations

import copy
import json
import struct
import tempfile
import threading
import unittest
import uuid
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

from nightcountry_core.creator import Conflict, TemplateStudio
from nightcountry_core.visual_blueprint import (
    STARTER,
    inspect_layout,
    normalize,
    project,
)


class Reviewer:
    model = "fixture"

    def __init__(self):
        self.prompts = []

    def generate_json(self, *, system_prompt, user_prompt):
        self.prompts.append(user_prompt)
        return {
            "decision": "PASS",
            "summary": "The archive door is reachable.",
            "findings": [],
        }


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "world.sqlite"
        self.model = Reviewer()
        self.studio = TemplateStudio(self.db, self.model)
        self.addCleanup(lambda: self.studio.close())

    def cmd(self, key, op, rev=1, **kw):
        return self.studio.command(
            key, op, {"idempotency_key": uuid.uuid4().hex, "revision": rev, **kw}
        )

    def test_paused_circuit_blocks_new_calls_but_not_replay_or_local_edits(self):
        key = self.cmd(None, "create")["id"]
        body = {"revision": 1, "idempotency_key": "before-pause"}
        prior = self.studio.command(key, "review", body)
        self.studio.circuit_paused = lambda: True
        self.assertEqual(prior, self.studio.command(key, "review", body))
        for op in ("review", "plan"):
            with self.assertRaisesRegex(Conflict, "paused"):
                self.cmd(key, op)
        self.assertEqual(1, len(self.model.prompts))
        self.cmd(key, "save", blueprint=STARTER)

    def test_raster_and_semantic_svg_are_pixel_identical(self):
        bp = copy.deepcopy(STARTER)
        bp["entities"][1]["name"] = "<door & passage>"
        svg, png = project(normalize(bp))
        root = ET.fromstring(svg)
        self.assertEqual(
            {e["id"] for e in bp["entities"]},
            {g.attrib["data-entity-id"] for g in root.findall("{*}g")},
        )
        self.assertIn("&lt;door &amp; passage&gt;", svg)
        width, height = struct.unpack(">2I", png[16:24])
        # Paint the serialized SVG rectangles, not the projection implementation.
        plane = [bytearray(width * 3) for _ in range(height)]
        for r in root.iter("{http://www.w3.org/2000/svg}rect"):
            x, y, w, h = (int(r.attrib[k]) for k in ("x", "y", "width", "height"))
            for row in plane[y : y + h]:
                row[x * 3 : (x + w) * 3] = bytes.fromhex(r.attrib["fill"][1:]) * w
        pos = png.index(b"IDAT")
        compressed = png[pos + 4 : pos + 4 + int.from_bytes(png[pos - 4 : pos], "big")]
        self.assertEqual(
            b"".join(b"\0" + r for r in plane), zlib.decompress(compressed)
        )

    def test_review_identity_replay_revision_gates_and_restart(self):
        key = self.cmd(None, "create")["id"]
        before = self.studio.view(key)
        body = {"revision": 1, "idempotency_key": "review-once"}
        review = self.studio.command(key, "review", body)
        self.assertEqual(review, self.studio.command(key, "review", body))
        self.assertEqual(
            [before["png"]], [p[1]["image_url"]["url"] for p in self.model.prompts]
        )
        self.cmd(key, "approve")
        self.cmd(key, "save", blueprint={**STARTER, "name": "Archive annex"})
        self.assertIsNone(self.studio.view(key)["review"])
        with self.assertRaises(Conflict):
            self.cmd(key, "review", rev=1)
        with self.assertRaises(Conflict):
            self.cmd(key, "publish", rev=2)
        self.cmd(key, "review", rev=2, mode="grid")
        self.assertIn("tile_observation", json.loads(self.model.prompts[-1]))
        self.cmd(key, "approve", rev=2)
        self.cmd(key, "publish", rev=2)
        self.studio.close()
        self.studio = TemplateStudio(self.db, self.model)
        self.assertEqual("PUBLISHED", self.studio.view(key)["status"])
        with self.assertRaises(Conflict):
            self.cmd(key, "save", rev=2, blueprint=STARTER)

    def test_model_cannot_approve_disconnected_or_overlapping_space(self):
        bp = copy.deepcopy(STARTER)
        bp["terrain"] = [row[:6] + "#" + row[7:] for row in bp["terrain"]]
        bp["entities"][-1].update(x=1, y=1)
        key = self.cmd(None, "create", blueprint=bp)["id"]
        issues = inspect_layout(bp)["issues"]
        self.assertTrue(any("overlaps" in x for x in issues))
        self.assertTrue(any("unreachable" in x for x in issues))
        self.assertEqual("NEEDS_REVISION", self.cmd(key, "review")["status"])
        with self.assertRaises(Conflict):
            self.cmd(key, "approve")

    def test_late_review_cannot_overwrite_an_edited_blueprint(self):
        key = self.cmd(None, "create")["id"]
        started, release = threading.Event(), threading.Event()
        original = self.model.generate_json

        def delayed(**kwargs):
            started.set()
            release.wait(4)
            return original(**kwargs)

        self.model.generate_json = delayed
        errors = []

        def submit():
            try:
                self.cmd(key, "review")
            except Conflict as e:
                errors.append(str(e))

        thread = threading.Thread(target=submit)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            self.cmd(key, "save", blueprint=STARTER)
        finally:
            release.set()
            thread.join(4)
        self.assertTrue(errors)
        self.assertEqual("DRAFT", self.studio.view(key)["status"])
        self.assertIsNone(self.studio.view(key)["review"])
