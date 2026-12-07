"""YFI daily videos (Phase B).

Rules (SRS 4.1 + Vinay, 14 Oct 2026; video count per day: Vinay, 31 Oct):
- Each day has its own 1 to 4 videos (setting video.per_day = the most a day), each watched for 30 seconds
  (video.seconds), checked by the server.
- Videos go in order; starting a video again (app closed) restarts its timer.
- The moment the day's last video is done (1 of 1, 3 of 3, 4 of 4 ...), ₹20 (video.reward) goes to the Product
  Wallet in the same request, once per day (ref yfi:{user}:{date}), no 11% cut. The count used for the ₹20 is
  read from the database in that request, never from the 30-second cache.
- A day without videos has none: no lock, no ₹20 (no fallback to another day's links any more).
- Active IDs from the activation date (Day 1) to Day 120 (video.days; bhaiya 7 Dec, was 150). A missed day is lost.
- Inactive IDs too (Vinay, 3 Nov: the Cash Book brings free members, the ₹20 pulls them to activate): from the
  sign-up date while inactive, only the first 30 calendar days (video.inactive_days; bhaiya 7 Dec, was no limit),
  the same ₹20 in the Product Wallet (only the Shop uses it, and the Shop needs an active ID) and the same login
  lock. These days have no day number and do not count: activation starts Day 1 of 120 fresh. Activating on a day
  already watched does not pay that day again.
- The day is the IST date. A video started before midnight must be started again after midnight.
- Start time (Vinay, 22 Oct): each day's videos go live at the admin's IST start time (default 12:00 AM).
  Before it the app is open (no lock, no ₹20 yet); from it the lock comes. A live day's time can move earlier,
  never later.
- Admin (Vinay, 31 Oct): add / edit / remove videos and delete a day until it goes live; once live only a link or
  title can change (the count stays, so no member's ₹20 rule changes mid-day). Past days are read only.
"""

import math
from datetime import time as dtime

from base import *
from models import responses as R
from mlmEngine import wallet_move
from models.model import DayVideosModel

videoApi = APIRouter()

_videos_cache: Dict[date, tuple] = {}
VIDEO_CACHE_SECONDS = 30
PLATFORM_HOSTS = {
    "youtube": ("youtube.com", "youtu.be"),
    "facebook": ("facebook.com", "fb.watch"),
    "instagram": ("instagram.com",),
}


DAY_ROWS_SQL = ("SELECT slot, platform, url, title FROM daily_videos WHERE video_date = $1 AND slot <= $2 "
                "ORDER BY slot")


async def day_videos(d: date, most: int) -> List[Dict]:
    """Day `d`'s own videos (1 to `most`, in order). Cached for 30 seconds, because every member opens this right
    after login: use it to SHOW videos, never to decide money (see _count_now)."""
    hit = _videos_cache.get(d)
    if hit and time.monotonic() - hit[0] < VIDEO_CACHE_SECONDS:
        return hit[1][0]
    rows = await cpo.fetch_all(DAY_ROWS_SQL, d, most)
    start = await cpo.fetch_val("SELECT start_time FROM video_day_times WHERE video_date = $1", d)
    _videos_cache[d] = (time.monotonic(), (rows, start))
    return rows


async def live_from(d: date) -> Optional[datetime]:
    """When day `d`'s videos go live (IST). None = no waiting (from 12:00 AM, or no videos that day).
    Uses the same 30-second cache as the links."""
    most = (await get_settings())["video"]["per_day"]
    rows = await day_videos(d, most)
    start = _videos_cache[d][1][1]
    if not rows or start is None:
        return None
    return datetime.combine(d, start, IST)


async def _count_now(d: date, most: int, conn=None) -> int:
    """How many videos day `d` has, read now from the database (the ₹20 rule uses this, not the cache)."""
    return await cpo.fetch_val("SELECT count(*) FROM daily_videos WHERE video_date = $1 AND slot <= $2",
                               d, most, conn=conn)


def day_no(activated_at: Optional[datetime], today: date) -> Optional[int]:
    """Activation date (IST) is Day 1."""
    if not activated_at:
        return None
    return (today - activated_at.astimezone(IST).date()).days + 1


async def _member_day(user_id: int) -> Dict:
    """Everything needed to decide what the member can do today."""
    s = (await get_settings())["video"]
    today = today_ist()
    u = await cpo.fetch_one("SELECT status, role, activated_at, created_at FROM users WHERE id = $1", user_id)
    n = day_no(u["activated_at"], today)
    free = u["role"] == "USER" and u["status"] == "inactive" and u["activated_at"] is None
    first_at = u["created_at"] if free else u["activated_at"]
    videos = await day_videos(today, s["per_day"])
    starts = await live_from(today)
    waiting = starts is not None and now_utc() < starts
    return {
        "s": s, "today": today, "day_no": n, "videos": [] if waiting else videos,
        "ready": bool(videos) and not waiting, "starts_at": starts if waiting else None,
        "free": free,
        # The first day that counts: activation (Day 1), or sign-up for an inactive ID.
        "since": first_at.astimezone(IST).date() if first_at else None,
        # An inactive ID: sign-up day + the next 29 days (30 calendar days, a missed day counts too).
        "free_over": free and (today - first_at.astimezone(IST).date()).days >= s["inactive_days"],
        "eligible": (free and (today - first_at.astimezone(IST).date()).days < s["inactive_days"])
                    or (u["role"] == "USER" and u["status"] == "active" and n is not None and 1 <= n <= s["days"]),
    }


async def _check_can_watch(md: Dict):
    if not md["eligible"]:
        if md["day_no"] and md["day_no"] > md["s"]["days"]:
            fail(400, f"Your {md['s']['days']} days of daily videos are complete.")
        if md["free_over"]:
            fail(400, f"Your {md['s']['inactive_days']} free days of daily videos are complete. "
                      f"Activate your ID to watch for {md['s']['days']} days more.")
        fail(400, "Daily videos are not open for your ID.")
    if md["starts_at"]:
        fail(400, f"Today's videos start at {md['starts_at'].astimezone(IST):%-I:%M %p}.")
    if not md["ready"]:
        fail(400, "There are no videos today. The app is open for you today.")


# ================================================================ member
@videoApi.get("/videos/today", response_model=R.Envelope[R.VideosToday])
async def videos_today(user=Depends(tokenRequired())):
    """Login window: today's videos and whether the app must stay locked until they are done."""
    md = await _member_day(user["id"])
    s = md["s"]
    row = await cpo.fetch_one(
        "SELECT done_slots, current_slot, current_started, rewarded_at, "
        "extract(epoch FROM now() - current_started) AS elapsed FROM video_days WHERE user_id = $1 AND watch_date = $2",
        user["id"], md["today"]) or {"done_slots": 0, "current_slot": None, "rewarded_at": None, "elapsed": None}
    # Active: only the 150 days since activation (the inactive days before it do not count). Inactive: all so far.
    earned = await cpo.fetch_one(
        "SELECT count(*) AS days, coalesce(sum(amount), 0) AS total FROM wallet_ledger WHERE user_id = $1 "
        "AND type = 'yfi_daily' AND (meta->>'date')::date >= $2",
        user["id"], md["since"] or md["today"])

    videos = []
    if md["eligible"]:
        for v in md["videos"]:
            if v["slot"] <= row["done_slots"]:
                status, left = "done", 0
            elif v["slot"] == row["current_slot"]:
                status, left = "running", max(0, math.ceil(s["seconds"] - float(row["elapsed"])))
            else:
                status, left = ("next" if v["slot"] == row["done_slots"] + 1 else "waiting"), s["seconds"]
            videos.append({**v, "status": status, "seconds_left": left})
    all_done = row["rewarded_at"] is not None
    return respond({"msg": "", "status": 200, "data": {
        "date": md["today"], "day_no": md["day_no"], "days_total": s["inactive_days"] if md["free"] else s["days"],
        "eligible": md["eligible"], "free_over": md["free_over"],
        "ready": md["ready"], "starts_at": md["starts_at"],
        "locked": md["eligible"] and md["ready"] and not all_done,
        "all_done": all_done, "done_count": row["done_slots"], "per_day": len(md["videos"]),
        "seconds": s["seconds"], "reward": rupees(s["reward"]), "videos": videos,
        "days_earned": earned["days"], "earned_total": rupees(earned["total"]),
        "max_total": rupees(s["reward"] * (s["inactive_days"] if md["free"] else s["days"])),
    }})


@videoApi.post("/videos/{slot}/start", response_model=R.Envelope[R.VideoStarted])
async def start_video(slot: int, user=Depends(tokenRequired())):
    """Starts (or restarts) the timer of the next video."""
    md = await _member_day(user["id"])
    await _check_can_watch(md)
    async with cpo.transaction() as conn:
        await cpo.execute("INSERT INTO video_days (user_id, watch_date) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                          user["id"], md["today"], conn=conn)
        row = await cpo.fetch_one("SELECT * FROM video_days WHERE user_id = $1 AND watch_date = $2 FOR UPDATE",
                                  user["id"], md["today"], conn=conn)
        if row["rewarded_at"]:
            fail(409, "Today's videos are done.")
        if slot <= row["done_slots"]:
            fail(409, f"Video {slot} is already watched.")
        if slot != row["done_slots"] + 1:
            fail(400, f"Watch video {row['done_slots'] + 1} first.")
        video = await cpo.fetch_one("SELECT slot, platform, url, title FROM daily_videos "
                                    "WHERE video_date = $1 AND slot = $2 AND slot <= $3",
                                    md["today"], slot, md["s"]["per_day"], conn=conn)
        if not video:
            fail(400, "This video is not in today's list. Please open the app again.")
        started = await cpo.fetch_val(
            "UPDATE video_days SET current_slot = $3, current_started = now(), "
            "log = jsonb_set(log, ARRAY[$4], jsonb_build_object('started', now(), "
            "'starts', coalesce((log->$4->>'starts')::int, 0) + 1)) "
            "WHERE user_id = $1 AND watch_date = $2 RETURNING current_started",
            user["id"], md["today"], slot, str(slot), conn=conn)
    return respond({"msg": "", "status": 200, "data": {**video, "started_at": started, "seconds": md["s"]["seconds"]}})


@videoApi.post("/videos/{slot}/complete", response_model=R.Envelope[R.VideoDone])
async def complete_video(slot: int, user=Depends(tokenRequired())):
    """Marks the running video as watched if 30 seconds passed (server time). The last one pays ₹20 right away."""
    md = await _member_day(user["id"])
    await _check_can_watch(md)
    s = md["s"]
    credited = 0
    async with cpo.transaction() as conn:
        row = await cpo.fetch_one(
            "SELECT *, extract(epoch FROM now() - current_started) AS elapsed FROM video_days "
            "WHERE user_id = $1 AND watch_date = $2 FOR UPDATE", user["id"], md["today"], conn=conn)
        if not row or row["current_slot"] != slot or row["current_started"] is None:
            if row and slot <= row["done_slots"]:
                fail(409, f"Video {slot} is already watched.")
            fail(400, "Start the video first.")
        left = math.ceil(s["seconds"] - float(row["elapsed"]))
        if left > 0:
            fail(400, f"Watch for {s['seconds']} seconds. {left} seconds left.")
        done = await cpo.fetch_val(
            "UPDATE video_days SET done_slots = done_slots + 1, current_slot = NULL, current_started = NULL, "
            "log = jsonb_set(log, ARRAY[$3], (log->$3) || jsonb_build_object('done', now())) "
            "WHERE user_id = $1 AND watch_date = $2 RETURNING done_slots", user["id"], md["today"], str(slot), conn=conn)
        count = await _count_now(md["today"], s["per_day"], conn)   # the database, never the cache
        if count == 0:
            fail(400, "There are no videos today. The app is open for you today.")
        if done >= count:
            await wallet_move(conn, user["id"], "product", s["reward"], "yfi_daily", f"yfi:{user['id']}:{md['today']}",
                              {"date": str(md["today"]), "day_no": md["day_no"]})
            await cpo.execute("UPDATE video_days SET rewarded_at = now() WHERE user_id = $1 AND watch_date = $2",
                              user["id"], md["today"], conn=conn)
            credited = s["reward"]
    return respond({"msg": f"All done! ₹{rupees(credited):g} added to your Product Wallet." if credited else "Video done.",
                    "status": 200, "data": {"done_count": done, "all_done": bool(credited), "credited": rupees(credited),
                                            "day_no": md["day_no"]}})


@videoApi.get("/videos/history", response_model=R.Envelope[R.VideoHistory])
async def videos_history(days: int = Query(14, ge=1, le=150), user=Depends(tokenRequired())):
    """'Last 14 days: 12 done, 2 missed' (only days since activation). A day without videos is `off`, not missed."""
    md = await _member_day(user["id"])
    if md["since"] is None:
        return respond({"msg": "", "status": 200, "data": {"days": [], "done": 0, "missed": 0}})
    # The days that count end at the last free day (inactive) or Day 120 (active); later days are not "missed".
    limit = md["s"]["inactive_days"] if md["free"] else md["s"]["days"]
    last = min(md["today"], md["since"] + timedelta(days=limit - 1))
    first = max(md["since"], last - timedelta(days=days - 1))
    done = {r["d"] for r in await cpo.fetch_all(
        "SELECT (meta->>'date')::date AS d FROM wallet_ledger WHERE user_id = $1 AND type = 'yfi_daily' "
        "AND created_at >= $2", user["id"], datetime.combine(first, datetime.min.time(), IST))}
    had = {r["video_date"] for r in await cpo.fetch_all(
        "SELECT DISTINCT video_date FROM daily_videos WHERE video_date BETWEEN $1 AND $2 AND slot <= $3",
        first, last, md["s"]["per_day"])}
    out = []
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        out.append({"date": d, "done": d in done, "off": d not in done and d not in had})
    # Today is not "missed" yet.
    missed = sum(1 for d in out if not d["done"] and not d["off"] and d["date"] != md["today"])
    return respond({"msg": "", "status": 200, "data": {"days": out, "done": sum(d["done"] for d in out), "missed": missed}})


# ================================================================ admin
async def missing_video_days(n: int = 7) -> List[Dict]:
    """Today and the next days without any video: members get no ₹20 on them (admin warning)."""
    most = (await get_settings())["video"]["per_day"]
    today = today_ist()
    rows = await cpo.fetch_all(
        "SELECT d::date AS date FROM generate_series($1::date, $2::date, interval '1 day') AS d "
        "WHERE NOT EXISTS (SELECT 1 FROM daily_videos v WHERE v.video_date = d::date AND v.slot <= $3) ORDER BY 1",
        today, today + timedelta(days=n - 1), most)
    return [{"date": r["date"]} for r in rows]


async def _live_now(d: date, conn=None) -> bool:
    """Members can watch day `d`'s videos right now: today, at least one video, after the start time.
    Read from the database (not the cache): admin changes depend on it."""
    if d != today_ist():
        return False
    if not await _count_now(d, (await get_settings())["video"]["per_day"], conn):
        return False
    start = await cpo.fetch_val("SELECT start_time FROM video_day_times WHERE video_date = $1", d, conn=conn)
    return start is None or now_utc() >= datetime.combine(d, start, IST)


def _day_status(d: date, links: int, start: Optional[dtime]) -> str:
    """ended (past, read only) | empty (no videos: no ₹20 that day) | live | scheduled."""
    today = today_ist()
    if d < today:
        return "ended"
    if links == 0:
        return "empty"
    if d == today and (start is None or now_utc() >= datetime.combine(d, start, IST)):
        return "live"
    return "scheduled"


async def _version(d: date, conn=None) -> str:
    """Changes whenever the day's videos or start time change: a save made from an old screen is refused."""
    r = await cpo.fetch_one(
        "SELECT (SELECT count(*) FROM daily_videos WHERE video_date = $1) AS n, "
        "(SELECT max(updated_at) FROM daily_videos WHERE video_date = $1) AS v, "
        "(SELECT updated_at FROM video_day_times WHERE video_date = $1) AS t", d, conn=conn)
    return f"{r['n']}|{r['v'].isoformat() if r['v'] else '-'}|{r['t'].isoformat() if r['t'] else '-'}"


async def _lock_day(conn, d: date):
    """One admin change of a day at a time (two admins, or a double tap)."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"videos:{d}")


@videoApi.get("/admin/videos", response_model=R.Envelope[R.AdminVideos])
async def admin_videos(day: Optional[date] = None, admin=Depends(tokenRequired(["ADMIN"]))):
    """One day (default tomorrow): its videos, start time and status. Past days can be opened to look at."""
    day = day or today_ist() + timedelta(days=1)
    most = (await get_settings())["video"]["per_day"]
    rows = await cpo.fetch_all(
        "SELECT v.slot, v.platform, v.url, v.title, v.updated_at, u.full_name AS updated_by_name "
        "FROM daily_videos v LEFT JOIN users u ON u.id = v.updated_by WHERE v.video_date = $1 AND v.slot <= $2 "
        "ORDER BY v.slot", day, most)
    start = await cpo.fetch_val("SELECT start_time FROM video_day_times WHERE video_date = $1", day)
    return respond({"msg": "", "status": 200, "data": {
        "date": day, "videos": rows, "per_day": most, "start_time": start,
        "status": _day_status(day, len(rows), start), "version": await _version(day),
        "missing_days": await missing_video_days()}})


@videoApi.get("/admin/videos/schedule", response_model=R.Envelope[List[R.VideoScheduleDay]])
async def video_schedule(days: int = Query(14, ge=1, le=60), admin=Depends(tokenRequired(["ADMIN"]))):
    """The last 3 days and the next `days` days: videos set, start time, status."""
    most = (await get_settings())["video"]["per_day"]
    today = today_ist()
    rows = await cpo.fetch_all(
        "SELECT d::date AS date, (SELECT count(*) FROM daily_videos v WHERE v.video_date = d::date AND v.slot <= $3) "
        "AS links, (SELECT start_time FROM video_day_times t WHERE t.video_date = d::date) AS start_time "
        "FROM generate_series($1::date, $2::date, interval '1 day') AS d ORDER BY 1",
        today - timedelta(days=3), today + timedelta(days=days - 1), most)
    return respond({"msg": "", "status": 200, "data": [
        {**r, "per_day": most, "status": _day_status(r["date"], r["links"], r["start_time"])} for r in rows]})


def _check_link(platform: str, url: str):
    from urllib.parse import urlparse

    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not any(host == h or host.endswith("." + h) for h in PLATFORM_HOSTS[platform]):
        fail(400, f"Use an https {platform.title()} link for this video.")


@videoApi.put("/admin/videos/{day}", response_model=R.Envelope[R.MissingDays])
async def set_day_videos(day: date, body: DayVideosModel, admin=Depends(tokenRequired(["ADMIN"]))):
    """Saves a day: `videos` is the day's whole list in order (video 1, 2 ...; up to video.per_day; an empty list
    removes them all; left out = unchanged) and / or the start time. Until the day goes live everything can change;
    once live only links and titles (same count) and the start time only earlier. Past days cannot be changed."""
    if day < today_ist():
        fail(400, "Past days cannot be changed.")
    if body.videos is None and body.start_time is None:
        fail(400, "Add a video or a start time.")
    most = (await get_settings())["video"]["per_day"]
    if body.videos is not None and len(body.videos) > most:
        fail(400, f"A day can have at most {most} videos.")
    for v in body.videos or []:
        _check_link(v.platform, v.url)
    async with cpo.transaction() as conn:
        await _lock_day(conn, day)
        if body.version is not None and body.version != await _version(day, conn):
            fail(409, "Someone changed this day just now. Open it again to see the latest videos.")
        old = await cpo.fetch_all("SELECT slot, platform, url, title FROM daily_videos WHERE video_date = $1 "
                                  "ORDER BY slot", day, conn=conn)
        old_time = await cpo.fetch_val("SELECT start_time FROM video_day_times WHERE video_date = $1", day, conn=conn)
        live = await _live_now(day, conn)
        if live and body.videos is not None and len(body.videos) != sum(1 for o in old if o["slot"] <= most):
            fail(409, "Today's videos are live: you can change a link or a title, not add or remove videos.")
        if live and body.start_time is not None and datetime.combine(day, body.start_time, IST) > now_utc():
            fail(409, "Today's videos are already live, so the start time can only move earlier.")
        if body.start_time is not None:
            await cpo.execute(
                "INSERT INTO video_day_times (video_date, start_time, updated_by) VALUES ($1, $2, $3) "
                "ON CONFLICT (video_date) DO UPDATE SET start_time = EXCLUDED.start_time, "
                "updated_by = EXCLUDED.updated_by, updated_at = now()", day, body.start_time, admin["id"], conn=conn)
        if body.videos is not None:
            by_slot = {o["slot"]: o for o in old}
            for slot, v in enumerate(body.videos, start=1):
                o = by_slot.get(slot)
                if o and (o["platform"], o["url"], o["title"]) == (v.platform, v.url, v.title):
                    continue   # unchanged: keeps who saved it and when
                await cpo.execute(
                    "INSERT INTO daily_videos (video_date, slot, platform, url, title, updated_by) "
                    "VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (video_date, slot) DO UPDATE SET "
                    "platform = EXCLUDED.platform, url = EXCLUDED.url, title = EXCLUDED.title, "
                    "updated_by = EXCLUDED.updated_by, updated_at = now()",
                    day, slot, v.platform, v.url, v.title, admin["id"], conn=conn)
            await cpo.execute("DELETE FROM daily_videos WHERE video_date = $1 AND slot > $2",
                              day, len(body.videos), conn=conn)
        await audit(conn, admin["id"], "videos_set", str(day),
                    {"old": old, "new": None if body.videos is None else [v.model_dump() for v in body.videos],
                     "old_start": str(old_time) if old_time else None,
                     "new_start": str(body.start_time) if body.start_time else None})
    _videos_cache.clear()
    return respond({"msg": "Videos saved.", "status": 200, "data": {"missing_days": await missing_video_days()}})


@videoApi.delete("/admin/videos/{day}", response_model=R.Envelope[R.MissingDays])
async def delete_day_videos(day: date, admin=Depends(tokenRequired(["ADMIN"]))):
    """Removes a day's videos and start time, if members cannot watch them yet. That day then has no videos."""
    if day < today_ist():
        fail(400, "Past days cannot be changed.")
    async with cpo.transaction() as conn:
        await _lock_day(conn, day)
        if await _live_now(day, conn):
            fail(409, "Today's videos are live and members are watching them. Fix a link instead.")
        old = await cpo.fetch_all("DELETE FROM daily_videos WHERE video_date = $1 RETURNING slot, platform, url, title",
                                  day, conn=conn)
        old_time = await cpo.fetch_val("DELETE FROM video_day_times WHERE video_date = $1 RETURNING start_time",
                                       day, conn=conn)
        if not old and old_time is None:
            fail(404, "No videos are set for this day.")
        await audit(conn, admin["id"], "videos_delete", str(day),
                    {"old": old, "old_start": str(old_time) if old_time else None})
    _videos_cache.clear()
    return respond({"msg": "Videos removed for this day.", "status": 200,
                    "data": {"missing_days": await missing_video_days()}})
