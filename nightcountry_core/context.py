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


def excerpt(value, chars, items, field=""):
    """Shorten narrative for this prompt only; references must stay addressable."""
    if isinstance(value, dict):
        return {k: excerpt(v, chars, items, k) for k, v in value.items()}
    if isinstance(value, list):
        return [excerpt(v, chars, items, field) for v in value[-items:]]
    if (isinstance(value, str) and not field.endswith(("_id", "_refs"))
            and field not in {"event", "place", "action"}):
        return value[:chars]
    return value


def compile_context(
    *,
    state: dict,
    agent_id: str,
    request: str,
    system_prompt: str,
    recall: list,
    working: list,
    conversation: list,
    session: dict | None = None,
    budget: int = 6000,
):
    """Current world/self and request are mandatory. Fit recent evidence by priority."""
    actor = next(a for a in state["agents"] if a["agent_id"] == agent_id)
    sheet = actor.get("rpg")
    if sheet:
        # The journal grows over the lifetime of a save. Keep only fixed-size
        # character facts in the mandatory part; fit individual tasks below.
        actor = {**actor, "rpg": {k: sheet[k] for k in ("attributes", "wallet")}}
    observation = {
        "world": state["world"],
        "place": {k: v for k, v in state["place"].items() if k != "terrain"},
        "self": actor,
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

    def fit_history():
        if not session:
            return fits()
        observation["compaction_summary"] = session["summary"]
        observation["recent_turns"] = session["recent_turns"]
        for chars, items in ((100, 3), (50, 2), (24, 1)):
            if fits():
                break
            observation["compaction_summary"] = excerpt(session["summary"], chars, items)
            observation["recent_turns"] = [
                excerpt(turn, chars, items) for turn in session["recent_turns"]
            ]
        return fits()

    # The labeled map already identifies visible objects, residents and exits.
    observation["ascii"] = state["ascii"]
    if not fit_history():
        del observation["ascii"]
        observation.update(quests=[], market=[])
        x, y = observation["self"]["x"], observation["self"]["y"]
        terrain = state["place"]["terrain"]
        observation["local_map"] = {"origin": [x, y], "terrain": [terrain[y][x]]}
        observation["targets"] = []
        if not fit_history():
            raise ValueError("required context exceeds configured budget")
        exits = {p["portal_id"]: p for p in state.get("portals", [])
                 if p["from_place_id"] == state["place"]["place_id"]}
        query = request.casefold()
        def relevance(entity):
            dest = exits.get(entity["entity_id"], {}).get("to_place_id")
            named = any(v and v.casefold() in query for v in (entity["entity_id"], entity["name"], dest))
            return (not named, entity["entity_id"] not in exits, abs(entity["x"]-x) + abs(entity["y"]-y))

        for entity in sorted(state["entities"], key=relevance):
            target = {k: entity[k] for k in ("entity_id", "name", "x", "y")}
            if p := exits.get(entity["entity_id"]):
                target["to_place_id"] = p["to_place_id"]
            observation["targets"].append(target)
            if cost(compact(observation["targets"])) > budget // 10 or not fit_history():
                observation["targets"].pop()
                break
        fit_history()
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
    tasks, market = [], []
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
        economy = state.get("economy", {})
        tasks = [*(sheet or {}).get("quests", [])[:12], *economy.get("commissions", [])]
        market = [{"market_place_id": economy.get("market_place_id")}, *economy.get("stock", []),
                  *economy.get("offers", [])]
    for name, values in (
        ("visible_entities", near),
        ("inventory", state["inventory"]),
        ("quests", tasks),
        ("market", market),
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
        "session_through_seq": session["through_seq"] if session else 0,
        "session_recent_turns": len(observation.get("recent_turns", [])),
        "session_tokens_estimated": cost(compact([
            observation["compaction_summary"], observation["recent_turns"]
        ])) if session else 0,
        "token_budget": budget,
        "tokens_estimated": cost(system_prompt) + cost(prompt),
        "included_memory_ids": included,
        "omitted_count": omitted,
        "world_version": state["world"]["version"],
        "event_cursor": state["event_cursor"],
    }
