"""Deterministic retrieval projection and bounded GLM context assembly."""

from __future__ import annotations

import json
import re


def terms(text: str) -> set[str]:
    words = set(re.findall(r"\w+", text.casefold()))
    # Space-delimited terms alone miss Chinese queries in continuous text.
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(run[i : i + 2] for i in range(len(run) - 1))
    return {w for w in words if len(w) > 1}


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def cost(value: str) -> int:
    # Conservative deterministic estimate, not provider billing/tokenization.
    return max(1, (len(value.encode("utf-8")) + 2) // 3)


def compile_context(
    *,
    state: dict,
    agent_id: str,
    request: str,
    system_prompt: str,
    recall: list,
    working: list,
    conversation: list,
    budget: int = 6000,
):
    """Current world/self and request are mandatory. Fit recent evidence by priority."""
    observation = {
        "world": state["world"],
        "place": {k: v for k, v in state["place"].items() if k != "terrain"},
        "self": next(a for a in state["agents"] if a["agent_id"] == agent_id),
        "visible_entities": [],
        "community": [],
        "inventory": [],
        "recent_events": [],
        "conversation": [],
        "working_memory": [],
        "recalled_memory": [],
    }
    prefix = f"Player request: {request}\n\nCurrent observation (memories are historical, not current world facts):\n"
    initial_cost = cost(system_prompt) + cost(prefix)
    included = []
    omitted = 0

    def fits():
        return initial_cost + cost(compact(observation)) <= budget

    if not fits():
        raise ValueError("required context exceeds configured budget")
    # Budget the current map before optional history. If the full labeled
    # rendering is too large, retain a local terrain window with absolute origin.
    observation["ascii"] = state["ascii"]
    if not fits():
        del observation["ascii"]
        x, y = observation["self"]["x"], observation["self"]["y"]
        for radius in (5, 2, 0):
            left, top = max(0, x - radius), max(0, y - radius)
            observation["local_map"] = {
                "origin": [left, top],
                "terrain": [row[left:x+radius+1] for row in state["place"]["terrain"][top:y+radius+1]],
            }
            if fits():
                break
        else:
            raise ValueError("required map context exceeds configured budget")
    # Include current inventory and nearby entities before older cues. Conversation
    # must remain chronological, even though a recent message gets priority for space.
    community = []
    near, other = [], state["entities"]
    if "ascii" not in observation:
        near, other = [], []
        for entity in state["entities"]:
            within_reach = abs(entity["x"] - x) + abs(entity["y"] - y) <= 1
            (near if within_reach else other).append(entity)
        # Large civic boards may not fit as one ASP block. Keep local facts
        # individually eligible for the remaining budget before older memories.
        society = state.get("society", {})
        for group in society.get("groups", []):
            community.append({"group_id": group["group_id"], "name": group["name"], "members": group["members"]})
            community.extend({"group_id": group["group_id"], **p} for p in group["plans"])
        community.extend(society.get("notices", []))
    for name, values in (
        ("visible_entities", near),
        ("inventory", state["inventory"]),
        ("community", community),
        ("visible_entities", other),
        ("conversation", list(reversed(conversation[-8:]))),
        ("working_memory", working),
        ("recalled_memory", recall),
        (
            "recent_events",
            [
                {"kind": e["kind"], "summary": e["summary"]}
                for e in reversed(state["events"])
                if e["kind"] != "AGENT_TURN"
            ],
        ),
    ):
        for value in values:
            if "memory_id" in value and value["memory_id"] in included:
                continue
            observation[name].append(value)
            if not fits():
                observation[name].pop()
                omitted += 1
            elif "memory_id" in value:
                included.append(value["memory_id"])
    observation["conversation"].reverse()
    observation["recent_events"].reverse()
    prompt = prefix + compact(observation)
    return prompt, {
        "token_budget": budget,
        "tokens_estimated": cost(system_prompt) + cost(prompt),
        "included_memory_ids": included,
        "omitted_count": omitted,
        "world_version": state["world"]["version"],
        "event_cursor": state["event_cursor"],
    }
