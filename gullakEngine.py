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


def row_start(position: int) -> bool:
    """1, 2, 4, 8, 16 ... : the first spot of a row of the line."""
    return position & (position - 1) == 0


async def _put(conn, user_id: Optional[int], kind: str, from_node: Optional[int], s: Dict) -> int:
    """One spot at the next free place. If that makes its parent full, the parent's owner is paid now and the
    owner's new spot goes to the waiting list (placed at the start of the next row)."""
    position = await cpo.fetch_val("UPDATE autopool_counter SET next_position = next_position + 1 WHERE id = 1 "
                                   "RETURNING next_position - 1", conn=conn)
    await cpo.insertion("autopool_nodes", {"position": position, "user_id": user_id, "kind": kind,
                                           "from_node": from_node}, conn=conn, returning=None)
    parent = await cpo.fetch_one(
        "UPDATE autopool_nodes SET children = children + 1, full_at = CASE WHEN children + 1 = 2 THEN now() END "
        "WHERE position = $1 RETURNING id, position, user_id, children", parent_of(position), conn=conn)
    if parent and parent["children"] == 2:
        owner, new_kind = await _spot_full(conn, parent, s)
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


async def _spot_full(conn, node: Dict, s: Dict) -> tuple:
    """A spot got its 2: ₹50 to its owner (or the company) now. Returns (owner of the new spot, its kind)."""
    ref = f"ap:{node['id']}"
    meta = {"spot": node["position"], "node_id": node["id"]}
    await company_add(conn, "autopool_held", -POOL_SHARE, f"ap:out:{node['id']}", node["user_id"], meta)
    state = await _owner_state(conn, node["user_id"])
    if state == "earn":
        await credit_income(conn, node["user_id"], POOL_SHARE, "autopool_income", ref, meta, eligible=True, s=s,
                            cut=GULLAK_CUT)
        return node["user_id"], "regen"
    if node["user_id"] is None:
        await company_add(conn, "autopool_company", POOL_SHARE, ref, None, meta)
    else:   # blocked / removed owner: like other income, the company takes it, and the new spot
        await company_add(conn, "lapse_autopool_income", POOL_SHARE, f"lapse:{ref}", None,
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
