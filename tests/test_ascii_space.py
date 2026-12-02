from __future__ import annotations

import unittest

from nightcountry_core.ascii_space import (
    ASCIISpaceCreator,
    EntityView,
    SpatialSnapshot,
    ViewerPolicy,
)


class ASCIISpaceCreatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = SpatialSnapshot(
            world_id="world_demo",
            world_version=7,
            place_id="place_cafe",
            sim_time="2026-07-23T14:20:00+08:00",
            width=7,
            height=5,
            terrain=(
                "#######",
                "#.....#",
                "#.....#",
                "#.....#",
                "#######",
            ),
            entities=(
                EntityView(
                    entity_id="agent_mira",
                    kind="AGENT",
                    name="米拉",
                    x=2,
                    y=2,
                    glyph="A",
                    public_state="IDLE",
                ),
                EntityView(
                    entity_id="object_table",
                    kind="TABLE",
                    name="橡木桌",
                    x=4,
                    y=2,
                    glyph="T",
                    public_state="INTACT",
                    actions=("examine", "use"),
                ),
                EntityView(
                    entity_id="secret_key",
                    kind="ITEM",
                    name="秘密钥匙",
                    x=5,
                    y=2,
                    glyph="*",
                    public_state="INTACT",
                    visibility="MASTER_ONLY",
                ),
            ),
        )

    def test_render_is_deterministic_and_uses_stable_entity_ids(self) -> None:
        creator = ASCIISpaceCreator()
        viewer = ViewerPolicy(viewer_id="agent_mira", role="PARTICIPANT")

        first = creator.render(self.snapshot, viewer)
        second = creator.render(self.snapshot, viewer)

        self.assertEqual(first.text, second.text)
        self.assertEqual(first.label_index, second.label_index)
        self.assertEqual(first.label_index["@ME"], "agent_mira")
        self.assertEqual(first.label_index["T01"], "object_table")
        self.assertIn("world_version=7", first.text)
        self.assertIn("@ME", first.text)
        self.assertIn("T01", first.text)
        self.assertIn("actions=examine,use", first.text)
        self.assertIn("visible=true", first.text)

    def test_participant_view_does_not_leak_master_only_entity(self) -> None:
        view = ASCIISpaceCreator().render(
            self.snapshot,
            ViewerPolicy(viewer_id="agent_mira", role="PARTICIPANT"),
        )

        self.assertNotIn("secret_key", view.text)
        self.assertNotIn("秘密钥匙", view.text)
        self.assertNotIn("secret_key", view.label_index.values())

    def test_master_view_can_include_master_only_entity(self) -> None:
        view = ASCIISpaceCreator().render(
            self.snapshot,
            ViewerPolicy(viewer_id="master", role="MASTER"),
        )

        self.assertIn("secret_key", view.label_index.values())
        self.assertIn("秘密钥匙", view.text)

    def test_previous_labels_are_reused_for_entities_that_remain_visible(self) -> None:
        view = ASCIISpaceCreator().render(
            self.snapshot,
            ViewerPolicy(viewer_id="agent_mira", role="PARTICIPANT"),
            previous_labels={"T07": "object_table"},
        )

        self.assertEqual(view.label_index["T07"], "object_table")
        self.assertNotIn("T01", view.label_index)

    def test_viewer_remains_visible_when_two_agents_share_a_cell(self) -> None:
        shared = SpatialSnapshot(
            world_id="world_demo",
            world_version=8,
            place_id="place_cafe",
            sim_time="2026-07-23T14:21:00+08:00",
            width=5,
            height=3,
            terrain=("#####", "#...#", "#####"),
            entities=(
                EntityView("agent_mira", "AGENT", "米拉", 2, 1, "@", "IDLE"),
                EntityView("agent_zed", "AGENT", "Zed", 2, 1, "A", "IDLE"),
            ),
        )

        view = ASCIISpaceCreator().render(
            shared,
            ViewerPolicy(viewer_id="agent_mira", role="PARTICIPANT"),
        )

        self.assertIn("|#.@.#|", view.text)
        self.assertEqual(view.label_index["@ME"], "agent_mira")
        self.assertIn("agent_zed", view.label_index.values())

    def test_invalid_ragged_terrain_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "equal width"):
            SpatialSnapshot(
                world_id="world_demo",
                world_version=1,
                place_id="bad",
                sim_time="2026-07-23T00:00:00Z",
                width=3,
                height=2,
                terrain=("###", "##"),
                entities=(),
            )


if __name__ == "__main__":
    unittest.main()
