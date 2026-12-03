"""Opt-in five-turn GLM collaboration; keep the new save to inspect it in Live Town."""

import argparse
from pathlib import Path

from examples.novel_world.seed import create_database
from nightcountry_core.engine import WorldEngine
from nightcountry_core.glm import GLMClient
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler


def festival_session(path, client):
    if not client.is_configured:
        raise ValueError("set GLM_API_KEY in the process environment")
    create_database(path)  # Refuses to overwrite an existing save.
    engine = WorldEngine(path)
    scheduler = SQLiteScheduler(path)
    try:
        runtime = AgentRuntime(engine, client, scheduler)
        turns = [
            (
                "keisuke",
                "FORM_GROUP",
                "在礼拜堂发起一个为灯花祭做准备的小组。自己决定小组名和自己的职责。",
            ),
            (
                "nido",
                "JOIN_GROUP",
                "查看当地社团。加入刚成立的灯花祭筹备小组，自己决定你能做什么。",
            ),
            (
                "keisuke",
                "PROPOSE_PLAN",
                "为你的社团提出一个具体的共同计划：约定在哪里集合，需要怎样的路牌。只承诺自己的工作。",
            ),
            (
                "nido",
                "AGREE_PLAN",
                "阅读这项计划，若与你的职责相符就正式同意，并承诺自己能做的一件事。",
            ),
            (
                "nido",
                "WRITE_SIGN",
                "按刚达成的约定立一块集合指示牌。选身旁一个相邻的空地格，自己拟定合适的牌名与文字。",
            ),
        ]
        events = []
        for aid, expected, prompt in turns:
            result = runtime.run_turn(agent_id=aid, user_input=prompt)
            event = result["action_event"]
            if not result["accepted"] or event["kind"] != expected:
                raise RuntimeError(
                    f"{aid}: expected {expected}; model outcome: {result['outcome']}"
                )
            events.append(event["summary"])
        return events, engine.world_state("keisuke")
    finally:
        scheduler.close()
        engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", required=True, type=Path, help="new Lanternflower SQLite save"
    )
    args = parser.parse_args()
    for line in festival_session(args.db, GLMClient())[0]:
        print(line)
