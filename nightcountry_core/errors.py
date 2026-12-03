class ActionRejected(RuntimeError):
    """An authoritative world rule rejected a proposed action."""


class StaleWorld(ActionRejected):
    """The action was based on an older world revision."""
