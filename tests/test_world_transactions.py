from __future__ import annotations

import unittest
from hashlib import sha256

from nightcountry_core.world import (
    CapacityExceeded,
    ContainerState,
    ItemDefinition,
    ItemStack,
    StaleRevision,
    TakeItemCommand,
    WorldState,
)


class WorldTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        cup = ItemDefinition(
            item_type_id="itemtype.cup",
            name="陶瓷杯",
            unit_weight_g=260,
            unit_volume_ml=330,
            stackable=True,
            max_stack=8,
        )
        source = ContainerState(
            container_id="cabinet",
            max_weight_g=100_000,
            max_volume_ml=100_000,
            max_distinct_stacks=20,
            revision=3,
        )
        inventory = ContainerState(
            container_id="inventory_mira",
            max_weight_g=1_000,
            max_volume_ml=2_000,
            max_distinct_stacks=4,
            revision=5,
        )
        stack = ItemStack(
            item_id="stack_cups",
            definition=cup,
            quantity=4,
            container_id="cabinet",
            revision=2,
        )
        self.world = WorldState(
            containers={source.container_id: source, inventory.container_id: inventory},
            items={stack.item_id: stack},
        )

    def test_take_splits_stack_and_conserves_quantity(self) -> None:
        result = self.world.take_item(
            TakeItemCommand(
                idempotency_key="take-1",
                item_id="stack_cups",
                quantity=1,
                source_container_id="cabinet",
                destination_container_id="inventory_mira",
                expected_item_revision=2,
                expected_source_revision=3,
                expected_destination_revision=5,
            )
        )

        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(self.world.items["stack_cups"].quantity, 3)
        moved = self.world.items[result.moved_item_id]
        self.assertEqual(moved.quantity, 1)
        self.assertEqual(moved.container_id, "inventory_mira")
        self.assertEqual(sum(item.quantity for item in self.world.items.values()), 4)
        self.assertEqual(self.world.container_weight_g("inventory_mira"), 260)

    def test_same_idempotency_key_returns_original_result_without_second_move(self) -> None:
        command = TakeItemCommand(
            idempotency_key="take-idempotent",
            item_id="stack_cups",
            quantity=1,
            source_container_id="cabinet",
            destination_container_id="inventory_mira",
            expected_item_revision=2,
            expected_source_revision=3,
            expected_destination_revision=5,
        )

        first = self.world.take_item(command)
        second = self.world.take_item(command)

        self.assertEqual(first, second)
        self.assertEqual(sum(item.quantity for item in self.world.items.values()), 4)
        self.assertEqual(self.world.container_weight_g("inventory_mira"), 260)

    def test_capacity_failure_has_no_partial_side_effect(self) -> None:
        self.world.containers["inventory_mira"].max_weight_g = 200

        with self.assertRaises(CapacityExceeded):
            self.world.take_item(
                TakeItemCommand(
                    idempotency_key="too-heavy",
                    item_id="stack_cups",
                    quantity=1,
                    source_container_id="cabinet",
                    destination_container_id="inventory_mira",
                    expected_item_revision=2,
                    expected_source_revision=3,
                    expected_destination_revision=5,
                )
            )

        self.assertEqual(self.world.items["stack_cups"].quantity, 4)
        self.assertEqual(len(self.world.items), 1)
        self.assertEqual(self.world.containers["cabinet"].revision, 3)
        self.assertEqual(self.world.containers["inventory_mira"].revision, 5)

    def test_volume_capacity_failure_has_no_partial_side_effect(self) -> None:
        self.world.containers["inventory_mira"].max_volume_ml = 100

        with self.assertRaises(CapacityExceeded):
            self.world.take_item(
                TakeItemCommand(
                    idempotency_key="too-large",
                    item_id="stack_cups",
                    quantity=1,
                    source_container_id="cabinet",
                    destination_container_id="inventory_mira",
                    expected_item_revision=2,
                    expected_source_revision=3,
                    expected_destination_revision=5,
                )
            )

        self.assertEqual(self.world.items["stack_cups"].quantity, 4)

    def test_distinct_stack_capacity_failure_has_no_partial_side_effect(self) -> None:
        filler = ItemStack(
            item_id="existing_item",
            definition=self.world.items["stack_cups"].definition,
            quantity=1,
            container_id="inventory_mira",
            revision=1,
        )
        self.world.items[filler.item_id] = filler
        self.world.containers["inventory_mira"].max_distinct_stacks = 1

        with self.assertRaises(CapacityExceeded):
            self.world.take_item(
                TakeItemCommand(
                    idempotency_key="too-many-stacks",
                    item_id="stack_cups",
                    quantity=1,
                    source_container_id="cabinet",
                    destination_container_id="inventory_mira",
                    expected_item_revision=2,
                    expected_source_revision=3,
                    expected_destination_revision=5,
                )
            )

        self.assertEqual(self.world.items["stack_cups"].quantity, 4)

    def test_derived_item_id_collision_does_not_mutate_source(self) -> None:
        key = "derived-id-collision"
        moved_id = f"itm_{sha256(key.encode()).hexdigest()[:16]}"
        self.world.items[moved_id] = ItemStack(
            item_id=moved_id,
            definition=self.world.items["stack_cups"].definition,
            quantity=1,
            container_id="inventory_mira",
            revision=1,
        )

        with self.assertRaisesRegex(Exception, "derived item id"):
            self.world.take_item(
                TakeItemCommand(
                    idempotency_key=key,
                    item_id="stack_cups",
                    quantity=1,
                    source_container_id="cabinet",
                    destination_container_id="inventory_mira",
                    expected_item_revision=2,
                    expected_source_revision=3,
                    expected_destination_revision=5,
                )
            )

        self.assertEqual(self.world.items["stack_cups"].quantity, 4)
        self.assertEqual(self.world.items["stack_cups"].revision, 2)
        self.assertEqual(self.world.containers["cabinet"].revision, 3)
        self.assertEqual(self.world.containers["inventory_mira"].revision, 5)

    def test_stale_revision_is_rejected(self) -> None:
        with self.assertRaises(StaleRevision):
            self.world.take_item(
                TakeItemCommand(
                    idempotency_key="stale",
                    item_id="stack_cups",
                    quantity=1,
                    source_container_id="cabinet",
                    destination_container_id="inventory_mira",
                    expected_item_revision=999,
                    expected_source_revision=3,
                    expected_destination_revision=5,
                )
            )


if __name__ == "__main__":
    unittest.main()
