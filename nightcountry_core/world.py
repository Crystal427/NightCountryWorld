from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from threading import RLock


class WorldTransactionError(RuntimeError):
    """Base class for rejected authoritative world commands."""


class StaleRevision(WorldTransactionError):
    pass


class CapacityExceeded(WorldTransactionError):
    pass


class InvalidCommand(WorldTransactionError):
    pass


@dataclass(frozen=True, slots=True)
class ItemDefinition:
    item_type_id: str
    name: str
    unit_weight_g: int
    unit_volume_ml: int
    stackable: bool
    max_stack: int

    def __post_init__(self) -> None:
        if self.unit_weight_g < 0 or self.unit_volume_ml < 0:
            raise ValueError("item weight and volume cannot be negative")
        if self.max_stack < 1:
            raise ValueError("max_stack must be at least one")


@dataclass(slots=True)
class ItemStack:
    item_id: str
    definition: ItemDefinition
    quantity: int
    container_id: str
    revision: int = 0

    def __post_init__(self) -> None:
        if self.quantity < 1:
            raise ValueError("item quantity must be at least one")
        if not self.definition.stackable and self.quantity != 1:
            raise ValueError("non-stackable items must have quantity one")
        if self.quantity > self.definition.max_stack:
            raise ValueError("item quantity exceeds definition max_stack")

    @property
    def total_weight_g(self) -> int:
        return self.definition.unit_weight_g * self.quantity

    @property
    def total_volume_ml(self) -> int:
        return self.definition.unit_volume_ml * self.quantity


@dataclass(slots=True)
class ContainerState:
    container_id: str
    max_weight_g: int
    max_volume_ml: int
    max_distinct_stacks: int
    revision: int = 0

    def __post_init__(self) -> None:
        if min(self.max_weight_g, self.max_volume_ml, self.max_distinct_stacks) < 0:
            raise ValueError("container capacities cannot be negative")


@dataclass(frozen=True, slots=True)
class TakeItemCommand:
    idempotency_key: str
    item_id: str
    quantity: int
    source_container_id: str
    destination_container_id: str
    expected_item_revision: int
    expected_source_revision: int
    expected_destination_revision: int


@dataclass(frozen=True, slots=True)
class CommandResult:
    status: str
    moved_item_id: str
    source_container_revision: int
    destination_container_revision: int
    event_id: str


class WorldState:
    """Small in-memory reference implementation of an authoritative aggregate.

    Production storage should execute the same validation and mutation sequence
    inside a database transaction with an event/outbox write. The prototype
    uses a lock so the public behavior remains atomic under threads.
    """

    def __init__(
        self,
        *,
        containers: dict[str, ContainerState],
        items: dict[str, ItemStack],
    ) -> None:
        self.containers = containers
        self.items = items
        self._results: dict[str, tuple[str, CommandResult]] = {}
        self._lock = RLock()

    def container_weight_g(self, container_id: str) -> int:
        self._require_container(container_id)
        return sum(
            item.total_weight_g
            for item in self.items.values()
            if item.container_id == container_id
        )

    def container_volume_ml(self, container_id: str) -> int:
        self._require_container(container_id)
        return sum(
            item.total_volume_ml
            for item in self.items.values()
            if item.container_id == container_id
        )

    def take_item(self, command: TakeItemCommand) -> CommandResult:
        fingerprint = self._command_fingerprint(command)
        with self._lock:
            existing = self._results.get(command.idempotency_key)
            if existing is not None:
                stored_fingerprint, result = existing
                if stored_fingerprint != fingerprint:
                    raise InvalidCommand("idempotency key was reused for a different command")
                return result

            self._validate_take(command)
            source = self.containers[command.source_container_id]
            destination = self.containers[command.destination_container_id]
            source_stack = self.items[command.item_id]

            if command.quantity == source_stack.quantity:
                moved_item = source_stack
                moved_item.container_id = destination.container_id
                moved_item.revision += 1
            else:
                source_stack.quantity -= command.quantity
                source_stack.revision += 1
                moved_id = self._derived_item_id(command.idempotency_key)
                moved_item = ItemStack(
                    item_id=moved_id,
                    definition=source_stack.definition,
                    quantity=command.quantity,
                    container_id=destination.container_id,
                    revision=1,
                )
                self.items[moved_id] = moved_item

            source.revision += 1
            destination.revision += 1
            result = CommandResult(
                status="COMPLETED",
                moved_item_id=moved_item.item_id,
                source_container_revision=source.revision,
                destination_container_revision=destination.revision,
                event_id=f"evt_{sha256(command.idempotency_key.encode()).hexdigest()[:16]}",
            )
            self._results[command.idempotency_key] = (fingerprint, result)
            return result

    def _validate_take(self, command: TakeItemCommand) -> None:
        if not command.idempotency_key:
            raise InvalidCommand("idempotency_key is required")
        if command.quantity < 1:
            raise InvalidCommand("quantity must be at least one")
        if command.source_container_id == command.destination_container_id:
            raise InvalidCommand("source and destination containers must differ")

        source = self._require_container(command.source_container_id)
        destination = self._require_container(command.destination_container_id)
        try:
            stack = self.items[command.item_id]
        except KeyError as exc:
            raise InvalidCommand(f"unknown item: {command.item_id}") from exc

        if stack.container_id != source.container_id:
            raise InvalidCommand("item is no longer in the expected source container")
        if stack.revision != command.expected_item_revision:
            raise StaleRevision("item revision is stale")
        if source.revision != command.expected_source_revision:
            raise StaleRevision("source container revision is stale")
        if destination.revision != command.expected_destination_revision:
            raise StaleRevision("destination container revision is stale")
        if command.quantity > stack.quantity:
            raise InvalidCommand("requested quantity exceeds available stack quantity")
        if command.quantity < stack.quantity:
            moved_id = self._derived_item_id(command.idempotency_key)
            if moved_id in self.items:
                raise InvalidCommand("derived item id already exists")

        added_weight = stack.definition.unit_weight_g * command.quantity
        added_volume = stack.definition.unit_volume_ml * command.quantity
        if self.container_weight_g(destination.container_id) + added_weight > destination.max_weight_g:
            raise CapacityExceeded("destination weight capacity would be exceeded")
        if self.container_volume_ml(destination.container_id) + added_volume > destination.max_volume_ml:
            raise CapacityExceeded("destination volume capacity would be exceeded")

        destination_stack_count = sum(
            1 for item in self.items.values() if item.container_id == destination.container_id
        )
        if destination_stack_count + 1 > destination.max_distinct_stacks:
            raise CapacityExceeded("destination distinct-stack capacity would be exceeded")

    def _require_container(self, container_id: str) -> ContainerState:
        try:
            return self.containers[container_id]
        except KeyError as exc:
            raise InvalidCommand(f"unknown container: {container_id}") from exc

    @staticmethod
    def _derived_item_id(idempotency_key: str) -> str:
        return f"itm_{sha256(idempotency_key.encode()).hexdigest()[:16]}"

    @staticmethod
    def _command_fingerprint(command: TakeItemCommand) -> str:
        canonical = "|".join(
            [
                command.item_id,
                str(command.quantity),
                command.source_container_id,
                command.destination_container_id,
                str(command.expected_item_revision),
                str(command.expected_source_revision),
                str(command.expected_destination_revision),
            ]
        )
        return sha256(canonical.encode()).hexdigest()
