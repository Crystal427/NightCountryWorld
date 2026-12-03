# Crowns, character sheets and commissions

Every participant starts with 24 crowns and a funded local starter quest. The station and
Lanternflower are separate saves, each with a market at its root place (station or square).
Older saves acquire these records on first open without replaying events or resetting progress.
Only the initial endowments issue currency; buying, selling, wages, payments and rewards
move existing crowns. The stall starts with 600 crowns and limited stock.

## Actions

Send these in the usual `POST /api/actions` envelope with an actor, expected version and
idempotency key, or ask the observed agent in Live Town. IDs come from its observation.
Money and quantities are positive integers. All mutations, including the event/outbox, commit together.

| Action | Fields | Rule |
| --- | --- | --- |
| PAY | target_id, amount | Another visible resident in the same place. |
| BUY / SELL | item_id, quantity | At the market, buy at the listed unit price or sell for half (rounded down). The destination must have room. |
| OFFER_TRADE | target_id, item_id, quantity, amount | Offer your goods to a local buyer at a **total** price. Posting alone moves nothing. |
| ACCEPT_TRADE / CANCEL_TRADE | offer_id | The buyer accepts in the original place; the seller may withdraw. Any change to the offered stack voids the quote. |
| WORK_SHIFT | — | Earn a wage from the stall’s till for 4 energy, plus 2 XP. Endurance and luck increase wages. |
| POST_COMMISSION | title, objective, goal, reward | Lock the entire reward in escrow. Objective: EXAMINE, WORK_SHIFT, WRITE_SIGN, CRAFT_LANTERN or POST_NOTICE; goal: 1–20. |
| ACCEPT_COMMISSION | quest_id | One local resident other than the issuer may accept. |
| UPDATE_COMMISSION | quest_id | Report work verified by the world: only accepted, matching actions by the assignee in the issuing place after acceptance count. No self-reported numbers. |
| CLAIM_COMMISSION | quest_id | After reporting the full goal, close the quest and collect its escrow and XP once. |
| ABANDON_COMMISSION | quest_id | The assignee may withdraw, or the issuer may cancel before acceptance. The quest is marked failed and the issuer refunded. |

For example, Rhea can post `{"type":"POST_COMMISSION","title":"Light the platform","objective":"CRAFT_LANTERN","goal":1,"reward":9}`.
Mara can accept its observed ID, build a lantern, update progress and claim. The issuer
cannot cancel after acceptance or choose the XP reward (4 XP per required action).

## Progression and visibility

Character attributes reflect each resident’s role. Craft determines fixture quality, charisma
affects social recovery from speaking, perception extends examination range, and endurance
can reduce travel fatigue. Building signs and lanterns earns 3 XP; every 20 total XP grants
a level and increases effective attributes up to 10.

The viewer’s structured state and ASP/1.0 projection include their sheet, journal, local
market stock, open commissions and consent-based offers. Recent ledger entries are in
`state.economy.ledger`; participants see only entries involving their wallet. The local
MASTER view can inspect the full economy’s recent entries. The ledger itself is append-only.
The Field Inspector shows the observed resident; Agents & Layered Memory can inspect a
different resident without moving them. These follow the existing trusted loopback viewer model.

For a one-call GLM purchase check, supply the provider key through the process environment:

```sh
NIGHT_COUNTRY_LIVE_RPG=1 python3 -m unittest discover -s tests -p test_economy.py -k live_glm_purchase
```
