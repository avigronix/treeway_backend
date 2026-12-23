"""Gullak ₹100 + autopool (Vinay + bhaiya, 4 Dec; HANDOFF §5).

- Any member (active or inactive) buys ONE Gullak for ₹100 (UTR, admin approves -> buy_gullak).
- ₹40 to the direct sponsor (Level 1 only) as income with the Gullak cut (2% TDS + 4% service + 5% Single Leg),
  ₹10 to the company (bhaiya, 4 Dec; was ₹50 / 10%). Sponsor inactive: held, paid once when the
  sponsor is activated (release_gullak_holds, called by activate_user). Sponsor blocked / removed / company: company.
- ₹50 into the autopool: one company-wide binary line. Spot p has children 2p, 2p+1 (parent p // 2), given in order
  from a counter, so it fills level by level, left first. Spot 1 is the company's.
- A spot that gets its 2 (2 x ₹50): ₹50 income to its owner at once (Gullak cut 11%; an inactive owner gets it too, and
  withdraws once active) and ₹50 makes a new spot for the same owner. The new spot waits and is placed at the start
  of the next new row, before the next bought spot (bhaiya's chart: row 3 = 3 bought + 1 new, row 10 = 384 + 128).
  No limit. Blocked / removed owner: the ₹50 and the new spot go to the company. Company spot: ₹50 company income,
  the new spot is the company's.

Money: company_ledger 'gullak_in' +₹100 per Gullak, 'gullak_company' ₹10 of it. 'autopool_held' +₹50 per Gullak and
−₹50 per full spot (members' money waiting in the line, kept out of profit). 'gullak_hold' +₹40 / −₹40 for an inactive
sponsor's share. Paid from a wallet: the wallet row 'gullak_buy' −₹100 (ref gullak:buy:{user}).
Every step runs inside the approval's transaction; every credit has a fixed ref, so nothing is paid twice.

₹100 plan (bhaiya 22-23 Dec, HANDOFF §5), switched on ONCE by an admin (start_new_plan; autopool_counter.new_plan_at):
- ₹70 to 15 levels: L1 ₹30 (the referral, 'gullak_direct'), L2 ₹7, L3 ₹6, L4 ₹5, L5 ₹4, L6 ₹3, L7-L12 ₹2, L13-L15 ₹1
  ('gullak_level'); the same 11% Gullak cut. ₹30 into the autopool. No company ₹10.
- Only a "Gullak holder" earns it: a member (active OR inactive) who has a Gullak. Not a holder / blocked / removed /
  the company ID: that level's money goes to the company. No hold any more (the old holds are still released).
- A level opens with "paid" directs (holder: a Gullak OR ₹987-active, not blocked / removed): 1 = L1-L7, 2 = L1-L15.
  The buyer is already counted for their sponsor, so L1 is always open for a holder. Closed level -> company.
- The autopool: every spot, old ones too, is now worth ₹30 (a full spot pays ₹30 and makes a ₹30 spot). At the
  switch the ₹20 more that each spot still waiting in the line had (₹50 -> ₹30) goes to the company
  ('autopool_cutover'), so 'autopool_held' stays exactly ₹30 x the spots still waiting.
"""

from typing import Dict, Optional

from base import cpo, fail, get_settings
from mlmEngine import company_add, credit_income

PRICE = 10000         # ₹100 (plan; fixed)
DIRECT_SHARE = 4000   # ₹40 to the sponsor (bhaiya, 4 Dec; was ₹50)
POOL_SHARE = 5000     # ₹50 into the autopool; a full spot pays this to its owner and uses the other ₹50 for a new spot
COMPANY_SHARE = PRICE - DIRECT_SHARE - POOL_SHARE   # ₹10 company income
# Gullak income's cut (bhaiya, 4 Dec): 2% TDS + 4% service + 5% Single Leg = 11% (other incomes keep 2 + 3 + 5).
# An inactive earner's 5% goes to the pool too; the Single Leg line has only activated IDs, so it ends with the company.
GULLAK_CUT = {"tds": 2, "service": 4, "single_leg": 5}

# ₹100 plan (bhaiya 22-23 Dec).
NEW_POOL_SHARE = 3000   # ₹30 into the autopool; every spot (old ones too) is worth ₹30 after the switch
NEW_LEVELS = {1: 3000, 2: 700, 3: 600, 4: 500, 5: 400, 6: 300, **{lv: 200 for lv in range(7, 13)},
              **{lv: 100 for lv in range(13, 16)}}
assert sum(NEW_LEVELS.values()) + NEW_POOL_SHARE == PRICE, "₹70 levels + ₹30 autopool = ₹100"
LEVELS_FIRST_DIRECT = 7   # 1 paid direct opens L1-L7, the 2nd opens L8-L15

# A direct who has "paid" in the ₹100 plan: bought the Gullak or ₹987-active, and not blocked / removed.
PAID_DIRECT_SQL = ("c.role = 'USER' AND (c.status = 'active' OR (c.status = 'inactive' AND "
                   "EXISTS (SELECT 1 FROM gullak_accounts g WHERE g.user_id = c.id)))")
# A Gullak holder who can earn: a member, active or inactive, with a Gullak.
HOLDER_SQL = ("m.role = 'USER' AND m.status IN ('active', 'inactive') AND "
              "EXISTS (SELECT 1 FROM gullak_accounts g WHERE g.user_id = m.id)")


def new_levels_need(level: int) -> int:
    """Paid directs a Gullak holder needs to earn at this level of the ₹100 plan."""
    return 1 if level <= LEVELS_FIRST_DIRECT else 2


# A direct who has not paid (for the 2-at-a-time limit): never ₹987-activated, no Gullak, not removed (a blocked one
# still takes a place: it can be unblocked).
UNPAID_DIRECTS_MAX = 2
UNPAID_DIRECTS_SQL = ("SELECT count(*) FROM users c WHERE c.sponsor_id = $1 AND c.role = 'USER' "
                      "AND c.activated_at IS NULL AND c.status <> 'removed' "
                      "AND NOT EXISTS (SELECT 1 FROM gullak_accounts g WHERE g.user_id = c.id)")


async def gullak_status(user: Dict) -> Dict:
    """For the member's screens (/users/me): is the ₹100 plan on, does this member hold a Gullak, and how far their
    ₹100-plan levels are open. unpaid_max None = no limit (₹987-active)."""
    on = await new_plan_on()
    has = bool(await cpo.fetch_val("SELECT 1 FROM gullak_accounts WHERE user_id = $1", user["id"]))
    holder = on and has and user["role"] == "USER" and user["status"] in ("active", "inactive")
    paid = unpaid = 0
    if holder:
        paid = await cpo.fetch_val(f"SELECT count(*) FROM users c WHERE c.sponsor_id = $1 AND {PAID_DIRECT_SQL}",
                                   user["id"])
        unpaid = await cpo.fetch_val(UNPAID_DIRECTS_SQL, user["id"])
    return {"plan_on": on, "has_gullak": has, "holder": holder, "paid_directs": paid, "unpaid_directs": unpaid,
            "unpaid_max": UNPAID_DIRECTS_MAX if holder and user["status"] != "active" else None,
            "levels_open": 0 if not holder else 15 if paid >= 2 else LEVELS_FIRST_DIRECT if paid >= 1 else 0}


async def new_plan_on(conn=None) -> bool:
    """The ₹100 plan is switched on (read from the database, never from the settings cache)."""
    return bool(await cpo.fetch_val("SELECT new_plan_at IS NOT NULL FROM autopool_counter WHERE id = 1", conn=conn))


async def inactive_holder(u: Dict, conn=None) -> bool:
    """A member who is not ₹987-active but may use the ₹100 plan's money (bhaiya 23 Dec): plan on, role USER,
    status inactive, has a Gullak. Such a member may withdraw and buy from the shop with the Income Wallet."""
    return u["status"] == "inactive" and u["role"] == "USER" and await new_plan_on(conn) and \
        bool(await cpo.fetch_val("SELECT 1 FROM gullak_accounts WHERE user_id = $1", u["id"], conn=conn))


async def not_active_msg(conn=None) -> str:
    return "Activate your ID or buy the ₹100 Gullak first." if await new_plan_on(conn) else "Activate your ID first."


def parent_of(position: int) -> int:
    return position // 2


async def _owner_state(conn, user_id: Optional[int]) -> str:
    """'earn' (active or inactive member), 'company' (no owner / company ID / blocked / removed)."""
    if user_id is None:
        return "company"
    row = await cpo.fetch_one("SELECT role, status FROM users WHERE id = $1", user_id, conn=conn)
    return "earn" if row and row["role"] == "USER" and row["status"] in ("active", "inactive") else "company"


async def buy_gullak(conn, user_id: int, payment_request_id: Optional[int], s: Optional[Dict] = None) -> int:
    """The ₹100 is in (admin approved the UTR, or it was taken from a wallet): opens the Gullak, pays / holds the
    sponsor's ₹40, ₹10 to the company, puts ₹50 in the autopool.
    Returns the member's first autopool spot. One at a time (advisory lock): spots are never given twice."""
    await cpo.advisory_lock(conn, "autopool")
    s = s or await get_settings(conn)
    user = await cpo.fetch_one("SELECT id, user_code, full_name, sponsor_id, role, status FROM users "
                               "WHERE id = $1 FOR UPDATE", user_id, conn=conn)
    if not user or user["role"] != "USER":
        fail(404, "Member not found.")
    if user["status"] not in ("active", "inactive"):
        fail(409, f"This ID is {user['status']}. Unblock it first, or reject the request.")
    opened = await cpo.insertion("gullak_accounts", {"user_id": user_id, "opening_charge": PRICE,
                                                     "payment_request_id": payment_request_id},
                                 conn=conn, returning="user_id", on_conflict_do_nothing=True)
    if opened is None:
        fail(409, "This member already has a Gullak. Reject this request (the money goes back by bank).")

    meta = {"from": user["user_code"], "from_name": user["full_name"], "payment_request": payment_request_id}
    # Under the autopool lock: the switch (start_new_plan) takes the same lock, so this buy sees one plan only.
    if await new_plan_on(conn):
        await company_add(conn, "gullak_in", PRICE, f"gullak:in:{user_id}", user_id, {**meta, "plan": 100})
        await _pay_levels(conn, user_id, meta, s)
        await company_add(conn, "autopool_held", NEW_POOL_SHARE, f"ap:in:{user_id}", user_id, meta)
        return await place_in_autopool(conn, user_id, "bought", s)

    await company_add(conn, "gullak_in", PRICE, f"gullak:in:{user_id}", user_id, meta)
    await company_add(conn, "gullak_company", COMPANY_SHARE, f"gullak:co:{user_id}", user_id, meta)

    # ₹50 to the direct sponsor only.
    # Locked: an activation of this sponsor at the same moment waits, so a hold is never made after its release.
    sponsor = await cpo.fetch_one("SELECT id, role, status FROM users WHERE id = $1 FOR UPDATE", user["sponsor_id"],
                                  conn=conn) if user["sponsor_id"] else None
    ref = f"gkdirect:{user_id}"
    if sponsor and sponsor["role"] == "USER" and sponsor["status"] == "inactive":
        await cpo.insertion("gullak_holds", {"sponsor_id": sponsor["id"], "buyer_id": user_id, "gross": DIRECT_SHARE},
                            conn=conn, returning=None)
        await company_add(conn, "gullak_hold", DIRECT_SHARE, f"gkhold:{user_id}", sponsor["id"], meta)
    else:
        ok = bool(sponsor and sponsor["role"] == "USER" and sponsor["status"] == "active")
        await credit_income(conn, sponsor["id"] if sponsor else None, DIRECT_SHARE, "gullak_direct", ref, meta,
                            eligible=ok, s=s, cut=GULLAK_CUT)

    # ₹50 into the autopool.
    await company_add(conn, "autopool_held", POOL_SHARE, f"ap:in:{user_id}", user_id, meta)
    return await place_in_autopool(conn, user_id, "bought", s)


async def _pay_levels(conn, buyer_id: int, meta: Dict, s: Dict):
    """₹100 plan: ₹70 up to 15 levels. The buyer's Gullak row is already in, so the buyer counts as their
    sponsor's paid direct."""
    uplines = await cpo.fetch_all(
        f"SELECT u.level, u.ancestor_id, ({HOLDER_SQL}) AS ok, d.n AS directs "
        "FROM user_uplines u JOIN users m ON m.id = u.ancestor_id "
        f"LEFT JOIN LATERAL (SELECT count(*)::int AS n FROM users c WHERE c.sponsor_id = m.id AND {PAID_DIRECT_SQL}) d "
        f"  ON {HOLDER_SQL} "
        "WHERE u.user_id = $1 AND u.level <= 15", buyer_id, conn=conn)
    by_level = {r["level"]: r for r in uplines}
    for level, amount in NEW_LEVELS.items():
        up = by_level.get(level)
        # L2-L15 never carry the buyer's name or ID (bhaiya 23 Dec: "Level N · ₹X" only); the ref keeps the buyer.
        lmeta = {**(meta if level == 1 else {}), "level": level, "plan": 100}
        opened = bool(up and up["ok"]) and up["directs"] >= new_levels_need(level)
        if up and up["ok"] and not opened:
            lmeta |= {"locked": True, "directs": up["directs"], "need": new_levels_need(level)}
        type_, ref = ("gullak_direct", f"gkdirect:{buyer_id}") if level == 1 else \
            ("gullak_level", f"gklvl:{buyer_id}:{level}")
        await credit_income(conn, up["ancestor_id"] if up else None, amount, type_, ref, lmeta, eligible=opened,
                            s=s, cut=GULLAK_CUT)


async def start_new_plan(conn, admin_id: int) -> Dict:
    """The admin switches the ₹100 plan on, once (never back). Spots still waiting in the line were worth ₹50; from
    now every spot is worth ₹30, so the ₹20 more each of them had goes to the company now."""
    await cpo.advisory_lock(conn, "autopool")
    c = await cpo.fetch_one("SELECT pool_share, new_plan_at FROM autopool_counter WHERE id = 1 FOR UPDATE", conn=conn)
    if c["new_plan_at"] is not None:
        fail(409, "The ₹100 plan is already on.", "AlreadyOn")
    held = await cpo.fetch_val("SELECT coalesce(sum(amount), 0)::bigint FROM company_ledger "
                               "WHERE type = 'autopool_held'", conn=conn)
    if held < 0 or held % POOL_SHARE:
        raise RuntimeError(f"autopool held {held} is not a whole number of ₹50 spots")
    waiting = held // POOL_SHARE
    extra = held - waiting * NEW_POOL_SHARE
    meta = {"spots_waiting": waiting, "old_share": POOL_SHARE, "new_share": NEW_POOL_SHARE, "by": admin_id}
    await company_add(conn, "autopool_held", -extra, "ap:cutover", None, meta)
    await company_add(conn, "autopool_cutover", extra, "ap:cutover:co", None, meta)
    await cpo.execute("UPDATE autopool_counter SET pool_share = $1, new_plan_at = now() WHERE id = 1",
                      NEW_POOL_SHARE, conn=conn)
    return {"spots_waiting": waiting, "to_company": extra}


def row_start(position: int) -> bool:
    """1, 2, 4, 8, 16 ... : the first spot of a row of the line."""
    return position & (position - 1) == 0


async def _put(conn, user_id: Optional[int], kind: str, from_node: Optional[int], s: Dict) -> int:
    """One spot at the next free place. If that makes its parent full, the parent's owner is paid now and the
    owner's new spot goes to the waiting list (placed at the start of the next row)."""
    c = await cpo.fetch_one("UPDATE autopool_counter SET next_position = next_position + 1 WHERE id = 1 "
                            "RETURNING next_position - 1 AS position, pool_share", conn=conn)
    position = c["position"]
    await cpo.insertion("autopool_nodes", {"position": position, "user_id": user_id, "kind": kind,
                                           "from_node": from_node}, conn=conn, returning=None)
    parent = await cpo.fetch_one(
        "UPDATE autopool_nodes SET children = children + 1, full_at = CASE WHEN children + 1 = 2 THEN now() END "
        "WHERE position = $1 RETURNING id, position, user_id, children", parent_of(position), conn=conn)
    if parent and parent["children"] == 2:
        owner, new_kind = await _spot_full(conn, parent, s, c["pool_share"])
        await cpo.insertion("autopool_waiting", {"user_id": owner, "kind": new_kind, "from_node": parent["id"]},
                            conn=conn, returning=None)
    return position


async def place_in_autopool(conn, user_id: Optional[int], kind: str, s: Dict) -> int:
    """A bought spot. At the start of a new row the waiting new spots go first (oldest first), then this one.
    Only the ones waiting before the row started are placed: new spots made while placing them wait for the next
    row. Returns the bought spot's position."""
    await cpo.advisory_lock(conn, "autopool")
    nxt = await cpo.fetch_val("SELECT next_position FROM autopool_counter WHERE id = 1", conn=conn)
    if row_start(nxt):
        waiting = await cpo.fetch_all("DELETE FROM autopool_waiting RETURNING id, user_id, kind, from_node", conn=conn)
        for w in sorted(waiting, key=lambda r: r["id"]):
            await _put(conn, w["user_id"], w["kind"], w["from_node"], s)
    return await _put(conn, user_id, kind, None, s)


async def _spot_full(conn, node: Dict, s: Dict, share: int) -> tuple:
    """A spot got its 2: `share` (₹50 old plan, ₹30 new) to its owner (or the company) now.
    Returns (owner of the new spot, its kind)."""
    ref = f"ap:{node['id']}"
    meta = {"spot": node["position"], "node_id": node["id"]}
    await company_add(conn, "autopool_held", -share, f"ap:out:{node['id']}", node["user_id"], meta)
    state = await _owner_state(conn, node["user_id"])
    if state == "earn":
        await credit_income(conn, node["user_id"], share, "autopool_income", ref, meta, eligible=True, s=s,
                            cut=GULLAK_CUT)
        return node["user_id"], "regen"
    if node["user_id"] is None:
        await company_add(conn, "autopool_company", share, ref, None, meta)
    else:   # blocked / removed owner: like other income, the company takes it, and the new spot
        await company_add(conn, "lapse_autopool_income", share, f"lapse:{ref}", None,
                          {**meta, "for_user": node["user_id"]})
    return None, "company"


async def release_gullak_holds(conn, sponsor_id: int, s: Optional[Dict] = None) -> int:
    """The sponsor was just activated: every held ₹50 is paid now (once). Returns how many."""
    holds = await cpo.fetch_all("UPDATE gullak_holds SET status = 'paid', paid_at = now() "
                                "WHERE sponsor_id = $1 AND status = 'held' RETURNING buyer_id, gross",
                                sponsor_id, conn=conn)
    if not holds:
        return 0
    s = s or await get_settings(conn)
    for h in holds:
        meta = {"buyer_id": h["buyer_id"], "held": True}
        await company_add(conn, "gullak_hold", -h["gross"], f"gkhold:{h['buyer_id']}:release", sponsor_id, meta)
        await credit_income(conn, sponsor_id, h["gross"], "gullak_direct", f"gkdirect:{h['buyer_id']}", meta,
                            eligible=True, s=s, cut=GULLAK_CUT)
    return len(holds)
