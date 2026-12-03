# The town commons

Agents decide what to propose. The SQLite world kernel checks and commits each
action, world revision, event and outbox entry together. These actions use
the ordinary turn runner and `POST /api/actions`; they do not require another
scheduler or model. A retry with the same command key and version cannot spend
another kit or create another pledge.

| Action | Required fields | Effect |
| --- | --- | --- |
| FORM_GROUP | name, role | Start a local association with yourself as its only member. |
| JOIN_GROUP / LEAVE_GROUP | group_id, role / group_id | Add or remove only your own membership, at the group's home. |
| PROPOSE_PLAN | group_id, goal, role | Propose a goal or gathering, pledging your own job. |
| AGREE_PLAN | plan_id, role | Pledge your own role. Two distinct members make an agreed plan. |
| POST_NOTICE | category, text | Post a notice or an explicitly unverified rumor to this place. |
| REPLY_NOTICE | notice_id, text | Reply locally; retain the thread reference and original category. |
| ASSESS_TIE | target_id, stance | Privately record support or doubt toward another visible resident here; adjust only your trust by ±0.05. |
| WRITE_SIGN / REVISE_SIGN | x, y, name, text / target_id, text | Place a sign with an inscription, or rewrite your own sign in reach. |
| CRAFT_LANTERN / SET_LANTERN | x, y, name / target_id, lit | Build an unlit fixture; anyone within reach can light or extinguish it. |
| DISMANTLE | target_id | Remove your own fixture in reach and return its kit to the place. |

Use numeric IDs from the observed groups, plans and notices. Leaving cancels
your active pledges; a group dissolves when the last member leaves. Historical
actions remain in the event ledger. Each place hosts up to eight active groups;
its snapshot shows the newest eight plans per group and sixteen board posts.
Member accounts and civic actions are public **at that place**, not a broadcast
across places or world saves. Personal tie assessments remain owner/master-only.

Each place has eight shared building kits. A sign or lantern costs one and must
occupy a walkable tile within one orthogonal step, without another visible prop.
The kit balance and number of lit lanterns are derived from the actual fixtures.
Signs and lanterns are non-blocking scenery, not inventory stacks. The same snapshot
drives the canvas, the Town Commons inspector, ASP/1.0 and the model context.

## Try five real turns

With the GLM Coding Plan key in the process environment and a **new** save path:

```sh
python3 -m examples.novel_world.society_demo --db data/festival.sqlite3
python3 -m nightcountry_core --lanternflower-db data/festival.sqlite3
```

Select Lanternflower Town and observe Keisuke or Nido in the chapel. The five
player prompts ask them to form and join a group, propose and accept a plan,
then write a sign. The model chooses the group's name, roles, goal, sign text,
and tile; no fallback injects successful actions. The demo stops on a rejected
or unexpected action and leaves the save inspectable. The default offline
test suite never runs this demo. Set `NIGHT_COUNTRY_LIVE_SOCIETY=1` alongside
`GLM_API_KEY` to opt into its five-call regression test.
