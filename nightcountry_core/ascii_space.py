from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


_LABEL_PREFIXES: dict[str, str] = {
    "AGENT": "A",
    "TABLE": "T",
    "CONTAINER": "C",
    "ITEM": "*",
    "DOOR": "D",
    "PORTAL": "P",
    "MACHINE": "M",
    "SEAT": "S",
    "RESOURCE": "R",
    "UNKNOWN": "?",
}


@dataclass(frozen=True, slots=True)
class EntityView:
    entity_id: str
    kind: str
    name: str
    x: int
    y: int
    glyph: str
    public_state: str
    visibility: str = "PUBLIC"
    actions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.glyph) != 1 or not self.glyph.isascii() or not self.glyph.isprintable():
            raise ValueError("glyph must be one printable ASCII character")


@dataclass(frozen=True, slots=True)
class SpatialSnapshot:
    world_id: str
    world_version: int
    place_id: str
    sim_time: str
    width: int
    height: int
    terrain: tuple[str, ...]
    entities: tuple[EntityView, ...]

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("snapshot dimensions must be positive")
        if len(self.terrain) != self.height:
            raise ValueError("terrain row count must equal height")
        if any(len(row) != self.width for row in self.terrain):
            raise ValueError("terrain rows must have equal width matching snapshot width")
        if any(not row.isascii() or not row.isprintable() for row in self.terrain):
            raise ValueError("terrain must contain printable ASCII characters only")
        for entity in self.entities:
            if not (0 <= entity.x < self.width and 0 <= entity.y < self.height):
                raise ValueError(f"entity {entity.entity_id} lies outside snapshot bounds")


@dataclass(frozen=True, slots=True)
class ViewerPolicy:
    viewer_id: str
    role: str

    @property
    def is_master(self) -> bool:
        return self.role.upper() == "MASTER"


@dataclass(frozen=True, slots=True)
class ASCIISpaceView:
    frame_id: str
    text: str
    label_index: Mapping[str, str]


class ASCIISpaceCreator:
    """Pure deterministic renderer for one immutable spatial snapshot."""

    def render(
        self,
        snapshot: SpatialSnapshot,
        viewer: ViewerPolicy,
        previous_labels: Mapping[str, str] | None = None,
    ) -> ASCIISpaceView:
        visible = tuple(
            entity
            for entity in snapshot.entities
            if self._is_visible(entity=entity, viewer=viewer)
        )
        labels = self._allocate_labels(visible, viewer, previous_labels or {})
        canvas = [list(row) for row in snapshot.terrain]

        # Render non-agent objects first and agents last so an actor remains visible
        # when several visible layers share a cell. The full entity index preserves
        # every visible entity regardless of this one-character canvas projection.
        for entity in sorted(
            visible,
            key=lambda item: (
                item.entity_id == viewer.viewer_id,
                item.kind.upper() == "AGENT",
                item.entity_id,
            ),
        ):
            canvas[entity.y][entity.x] = entity.glyph

        map_lines = ["+" + "-" * snapshot.width + "+"]
        map_lines.extend("|" + "".join(row) + "|" for row in canvas)
        map_lines.append("+" + "-" * snapshot.width + "+")

        entity_lines = []
        for label, entity_id in labels.items():
            entity = next(item for item in visible if item.entity_id == entity_id)
            actions = ",".join(entity.actions)
            entity_lines.append(
                f"{label}|entity_id={entity.entity_id}|kind={entity.kind}"
                f"|name={entity.name}|pos={entity.x},{entity.y}|state={entity.public_state}"
                f"|visible=true|actions={actions}"
            )

        frame_id = f"{snapshot.world_id}:{snapshot.place_id}:v{snapshot.world_version}:{viewer.viewer_id}"
        text = "\n".join(
            [
                "[ASP/1.0 HEADER]",
                f"frame_id={frame_id}",
                f"world_id={snapshot.world_id}",
                f"world_version={snapshot.world_version}",
                f"viewer_id={viewer.viewer_id}",
                f"place_id={snapshot.place_id}",
                f"sim_time={snapshot.sim_time}",
                f"viewport=x:0,y:0,w:{snapshot.width},h:{snapshot.height}",
                "",
                "[MAP]",
                *map_lines,
                "",
                "[LEGEND]",
                "@ME=viewer",
                "A=agent",
                "#=wall",
                ".=walkable_floor",
                "",
                "[ENTITIES]",
                *entity_lines,
            ]
        )
        return ASCIISpaceView(
            frame_id=frame_id,
            text=text,
            label_index=MappingProxyType(dict(labels)),
        )

    @staticmethod
    def _is_visible(entity: EntityView, viewer: ViewerPolicy) -> bool:
        if viewer.is_master:
            return True
        return entity.visibility.upper() not in {"MASTER_ONLY", "HIDDEN"}

    def _allocate_labels(
        self,
        entities: tuple[EntityView, ...],
        viewer: ViewerPolicy,
        previous_labels: Mapping[str, str],
    ) -> dict[str, str]:
        visible_by_id = {entity.entity_id: entity for entity in entities}
        labels: dict[str, str] = {}
        assigned_ids: set[str] = set()

        if viewer.viewer_id in visible_by_id:
            labels["@ME"] = viewer.viewer_id
            assigned_ids.add(viewer.viewer_id)

        for label, entity_id in sorted(previous_labels.items()):
            entity = visible_by_id.get(entity_id)
            if entity is None or entity_id in assigned_ids or label == "@ME":
                continue
            expected_prefix = _LABEL_PREFIXES.get(entity.kind.upper(), "O")
            if not label.startswith(expected_prefix):
                continue
            labels[label] = entity_id
            assigned_ids.add(entity_id)

        for entity in sorted(entities, key=lambda item: item.entity_id):
            if entity.entity_id in assigned_ids:
                continue
            prefix = _LABEL_PREFIXES.get(entity.kind.upper(), "O")
            number = 1
            while f"{prefix}{number:02d}" in labels:
                number += 1
            labels[f"{prefix}{number:02d}"] = entity.entity_id
            assigned_ids.add(entity.entity_id)

        return labels
