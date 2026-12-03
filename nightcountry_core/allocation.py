"""Per-resident admission policy. Rest bands partition the operator's global bounds."""

TIERS = {
    # weight, scheduler priority, context tokens, history threshold, rest band
    "core": (4, 80, 8200, 2400, 0, 2),
    "supporting": (2, 50, 6800, 1800, 1, 4),
    "background": (1, 25, 5600, 1000, 3, 5),
}


def allocation(tier, bounds=(300, 1800)):
    weight, priority, budget, threshold, low, high = TIERS[tier]
    minimum, maximum = bounds
    span = maximum - minimum
    return {
        "tier": tier,
        "weight": weight,
        "priority": priority,
        "token_budget": budget,
        "threshold_tokens": threshold,
        "min_rest_seconds": minimum + span * low // 5,
        "max_rest_seconds": minimum + span * high // 5,
    }
