"""One mint, market and currency per save. All mutations use the world transaction."""

from .community import check_fields, local_id, short_text
from .errors import ActionRejected


CURRENCY = "crowns"
MARKET = "market"
STOCK = "stock:market"
ECONOMY_FIELDS = {
    "PAY": "target_id amount",
    "OFFER_TRADE": "target_id item_id quantity amount",
    "ACCEPT_TRADE": "offer_id",
    "CANCEL_TRADE": "offer_id",
    "BUY": "item_id quantity",
    "SELL": "item_id quantity",
    "WORK_SHIFT": "",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets(
    account TEXT PRIMARY KEY,
    balance INTEGER NOT NULL CHECK(typeof(balance)='integer' AND balance>=0));
CREATE TABLE IF NOT EXISTS currency_ledger(
    entry_id INTEGER PRIMARY KEY,
    debit TEXT REFERENCES wallets(account), credit TEXT NOT NULL REFERENCES wallets(account),
    amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>0),
    reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(debit IS NULL OR debit<>credit));
CREATE INDEX IF NOT EXISTS ledger_debit ON currency_ledger(debit,entry_id);
CREATE INDEX IF NOT EXISTS ledger_credit ON currency_ledger(credit,entry_id);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON currency_ledger
BEGIN SELECT RAISE(ABORT,'ledger is immutable'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON currency_ledger
BEGIN SELECT RAISE(ABORT,'ledger is immutable'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_replace BEFORE INSERT ON currency_ledger
WHEN EXISTS(SELECT 1 FROM currency_ledger WHERE entry_id=NEW.entry_id)
BEGIN SELECT RAISE(ABORT,'ledger is immutable'); END;
CREATE TABLE IF NOT EXISTS trade_offers(
    offer_id INTEGER PRIMARY KEY AUTOINCREMENT, seller TEXT NOT NULL, buyer TEXT NOT NULL,
    place_id TEXT NOT NULL, item_id TEXT NOT NULL, revision INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity>0), amount INTEGER NOT NULL CHECK(amount>0));
CREATE INDEX IF NOT EXISTS offers_by_buyer ON trade_offers(buyer);
CREATE INDEX IF NOT EXISTS offers_by_seller ON trade_offers(seller);
CREATE INDEX IF NOT EXISTS offers_by_item ON trade_offers(item_id);
CREATE TRIGGER IF NOT EXISTS retire_stale_offers AFTER UPDATE OF revision ON entities
WHEN OLD.kind='ITEM' AND NEW.revision<>OLD.revision
BEGIN DELETE FROM trade_offers WHERE item_id=OLD.entity_id; END;
"""


def purse(owner):
    return "resident:" + owner


def positive(value, limit=1000000):
    if type(value) is not int or not 1 <= value <= limit:
        raise ActionRejected(f"expected a whole number between 1 and {limit}")
    return value


def unit_value(item):
    # Intrinsic value survives stack splits and is independent of its owner.
    return max(2, min(100, 2 + item["weight_g"] // 80 + item["volume_ml"] // 120))


class EconomyRules:
    def _transfer(self, debit, credit, amount, reason):
        positive(amount)
        if debit == credit:
            raise ActionRejected("choose a different recipient")
        if debit is not None and not self._db.execute(
            "UPDATE wallets SET balance=balance-? WHERE account=? AND balance>=?",
            (amount, debit, amount),
        ).rowcount:
            raise ActionRejected("insufficient funds")
        if not self._db.execute("UPDATE wallets SET balance=balance+? WHERE account=?",
                                (amount, credit)).rowcount:
            raise ActionRejected("wallet does not exist")
        self._db.execute("INSERT INTO currency_ledger(debit,credit,amount,reason) VALUES(?,?,?,?)",
                         (debit, credit, amount, reason))

    def _open_wallet(self, account, endowment):
        created = self._db.execute("INSERT OR IGNORE INTO wallets VALUES(?,0)", (account,)).rowcount
        if created and endowment:
            self._transfer(None, account, endowment, "Opening grant")
        return created

    def _seed_market(self, world):
        if not self._open_wallet(MARKET, 600):
            return
        self._db.execute(
            """INSERT INTO containers(world_id,container_id,owner_id,max_weight_g,max_volume_ml,
               max_distinct_stacks,is_open) VALUES(?,?,?,1000000,1000000,2000,0)""",
            (world, STOCK, MARKET),
        )
        for key, name, weight, volume in (("ration", "Travel ration", 160, 180),
                                           ("cloth", "Woven cloth", 80, 240)):
            self._insert_entity(world, "wares-" + key, "ITEM", name, None, None, None, "*",
                                "PUBLIC", f"{name} from the town stall.",
                                {"weight_g": weight, "volume_ml": volume, "quantity": 8},
                                container_id=STOCK)

    def _market_place(self, world):
        return self._db.execute("SELECT root_place_id FROM worlds WHERE world_id=?", (world,)).fetchone()[0]

    def _trade_peer(self, actor, target):
        peer = self._target_entity(actor["world_id"], target, "PARTICIPANT")
        if (target == actor["entity_id"] or peer["kind"] != "AGENT" or peer["visibility"] != "PUBLIC"
                or peer["place_id"] != actor["place_id"]
                or self._agent_row(actor["world_id"], target)["role"] != "PARTICIPANT"):
            raise ActionRejected("choose another resident in this place")

    def _goods(self, world, item_id, container, quantity):
        item = self._target_entity(world, item_id, "PARTICIPANT")
        if item["kind"] != "ITEM" or item["container_id"] != container or quantity > item["quantity"]:
            raise ActionRejected("the requested stock is not available")
        return item

    def _economy_action(self, action, actor, key):
        kind = action["type"]
        check_fields(action, ECONOMY_FIELDS[kind])
        world, aid, place = actor["world_id"], actor["entity_id"], actor["place_id"]
        inv, wallet = "inventory:" + aid, purse(aid)
        if kind in ("BUY", "SELL", "WORK_SHIFT") and place != self._market_place(world):
            raise ActionRejected("visit the town market first")
        if kind == "WORK_SHIFT":
            stats = self._attributes(aid)
            wage = 2 + (stats["endurance"] + stats["luck"]) // 4
            self._transfer(MARKET, wallet, wage, "Market shift")
            self._gain_xp(aid, 2)
            return f"{actor['name']} earned {wage} crowns working at the stall.", "LOCAL"
        if kind in ("PAY", "OFFER_TRADE"):
            target = short_text(action, "target_id", 120)
            self._trade_peer(actor, target)
            amount = positive(action["amount"])
            if kind == "PAY":
                self._transfer(wallet, purse(target), amount, "Payment")
                return f"{aid} paid {target} {amount} crowns.", "OWNER_ONLY"
        if kind in ("BUY", "SELL", "OFFER_TRADE"):
            quantity = positive(action["quantity"])
            item = self._goods(world, short_text(action, "item_id", 120),
                               STOCK if kind == "BUY" else inv, quantity)
            if kind == "OFFER_TRADE":
                self._db.execute(
                    """INSERT INTO trade_offers(seller,buyer,place_id,item_id,revision,quantity,amount)
                       VALUES(?,?,?,?,?,?,?)""",
                    (aid, target, place, item["entity_id"], item["revision"], quantity, amount),
                )
                return f"{aid} offered {target} {quantity} × {item['name']} for {amount} crowns.", "OWNER_ONLY"
            buying = kind == "BUY"
            amount = quantity * (unit_value(item) if buying else unit_value(item) // 2)
            self._transfer(wallet if buying else MARKET, MARKET if buying else wallet, amount,
                           f"{kind.title()}: {quantity} × {item['name']}")
            self._move_stack(item, inv if buying else STOCK, quantity, key)
            return f"{aid} {'bought' if buying else 'sold'} {quantity} × {item['name']} for {amount} crowns.", "LOCAL"
        offer = self._db.execute("SELECT * FROM trade_offers WHERE offer_id=?",
                                 (local_id(action, "offer_id"),)).fetchone()
        if not offer or aid != offer["seller" if kind == "CANCEL_TRADE" else "buyer"]:
            raise ActionRejected("no such trade offer for this resident")
        if kind == "ACCEPT_TRADE":
            seller = offer["seller"]
            self._trade_peer(actor, seller)
            item = self._goods(world, offer["item_id"], "inventory:" + seller, offer["quantity"])
            if place != offer["place_id"] or item["revision"] != offer["revision"]:
                raise ActionRejected("trade offer is stale")
            self._transfer(wallet, purse(seller), offer["amount"], "Trade: " + item["name"])
            self._move_stack(item, inv, offer["quantity"], key)
        self._db.execute("DELETE FROM trade_offers WHERE offer_id=?", (offer["offer_id"],))
        return f"{aid} {'accepted' if kind == 'ACCEPT_TRADE' else 'canceled'} trade #{offer['offer_id']}.", "OWNER_ONLY"

    def _economy_view(self, actor, role):
        aid, world, place = actor["entity_id"], actor["world_id"], actor["place_id"]
        market = self._market_place(world)
        stock = []
        if place == market:
            for row in self._db.execute("SELECT * FROM entities WHERE world_id=? AND container_id=? ORDER BY name,entity_id",
                                        (world, STOCK)):
                stock.append({"item_id": row["entity_id"], "name": row["name"], "quantity": row["quantity"],
                              "unit_price": unit_value(row)})
        offers = [dict(r) for r in self._db.execute(
            """SELECT o.offer_id,o.seller,o.buyer,o.item_id,e.name,o.quantity,o.amount FROM trade_offers o
               JOIN entities e ON e.world_id=? AND e.entity_id=o.item_id AND e.revision=o.revision
               WHERE o.place_id=? AND (o.buyer=? OR o.seller=?) ORDER BY o.offer_id DESC LIMIT 20""",
            (world, place, aid, aid))]
        clause, args = ("", ()) if role == "MASTER" else ("WHERE debit=? OR credit=?", (purse(aid), purse(aid)))
        ledger = [dict(r) for r in self._db.execute(
            "SELECT * FROM currency_ledger " + clause + " ORDER BY entry_id DESC LIMIT 30", args)]
        return {"currency": CURRENCY, "market_place_id": market, "stock": stock, "offers": offers, "ledger": ledger}
