import json
import re
import time
import requests

BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = "hotel_gqxY58TmQeBHbM-wTSxZ36pQ"  # Rotate after your run

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}

RETRY_STATUSES = {429, 500, 502, 503, 504}
MIN_REQUEST_INTERVAL = 0.25  # ~4 req/sec, safely under the 5 req/sec limit
_last_request_at = 0.0

ACCESSIBILITY_RE = re.compile(
    r"\b(wheelchair|accessible|accessibility|step[- ]?free|ground[- ]?floor|elevator|lift|"
    r"cannot use stairs|can't use stairs|no stairs|stairs)\b",
    re.IGNORECASE,
)
HEIGHTS_RE = re.compile(
    r"\b(scared of heights|fear of heights|afraid of heights)\b",
    re.IGNORECASE,
)
MAX_FLOOR_RE = re.compile(
    r"\b(?:not above|nothing above|no higher than|at most|max(?:imum)?)\s+(?:the\s+)?"
    r"(?:(\d+)(?:st|nd|rd|th)?|first|second|third|fourth)\s+floor\b",
    re.IGNORECASE,
)
BIGGER_BED_RE = re.compile(
    r"\b(bigger bed|larger bed|extra bed|joining me|plus one|twin to double|king|queen)\b",
    re.IGNORECASE,
)

WORD_TO_FLOOR = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
}


class DayOverError(Exception):
    pass


class AlreadyRepliedError(Exception):
    pass


def norm_id(val):
    return None if val is None else str(val).strip()


def parse_floor(val):
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("g", "ground"):
            return 0
        if s in WORD_TO_FLOOR:
            return WORD_TO_FLOOR[s]
        m = re.match(r"^(-?\d+)", s)
        if m:
            return int(m.group(1))
    return None


def request_json(method, path, params=None, payload=None, max_retries=5):
    global _last_request_at
    url = f"{BASE_URL}{path}"

    for attempt in range(max_retries):
        elapsed = time.monotonic() - _last_request_at
        if elapsed < MIN_REQUEST_INTERVAL:
            time.sleep(MIN_REQUEST_INTERVAL - elapsed)

        try:
            _last_request_at = time.monotonic()
            resp = requests.request(
                method=method,
                url=url,
                headers=HEADERS,
                params=params,
                json=payload,
                timeout=15,
            )
            if resp.status_code == 410:
                raise DayOverError(resp.text[:200])

            if resp.status_code == 409 and path == "/reply":
                raise AlreadyRepliedError(resp.text[:200])

            if resp.status_code in RETRY_STATUSES:
                delay = min(1.5 * (2**attempt), 8.0)
                print(f"[WARN] {method} {path} -> {resp.status_code}, retrying in {delay:.1f}s")
                time.sleep(delay)
                continue

            if resp.status_code >= 400:
                print(f"[ERR] {method} {path} -> {resp.status_code}: {resp.text[:250]}")
                return None

            if not resp.text.strip():
                return {}
            return resp.json()
        except (DayOverError, AlreadyRepliedError):
            raise
        except requests.RequestException as exc:
            delay = min(1.5 * (2**attempt), 8.0)
            print(f"[WARN] {method} {path} error: {exc}, retrying in {delay:.1f}s")
            time.sleep(delay)

    return None


def extract_list(data, *keys):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
    return []


def classify_reply(text):
    lower = (text or "").lower()
    topics = []
    escalate = False

    rules = [
        ("safety", ("safety", "hazard", "leak", "fire", "injury", "police", "threat", "carbon monoxide", "gas", "smoke")),
        ("room_problem", ("room", "dirty", "stain", "ac", "air con", "heat", "shower", "toilet", "broken", "repair", "door", "lock", "towel", "bed", "wheelchair", "accessible", "step-free", "floor", "heights", "stairs")),
        ("noise", ("noise", "loud", "party", "music", "construction", "neighbor")),
        ("late_arrival", ("late", "delayed", "midnight", "tomorrow morning")),
        ("early_checkin", ("early", "check in early", "checkin early")),
        ("refund", ("refund", "charge", "overcharged", "invoice", "bill")),
        ("lost_property", ("lost", "forgot", "left behind", "missing item")),
    ]
    for topic, words in rules:
        if any(w in lower for w in words):
            topics.append(topic)

    if "safety" in topics or "manager" in lower:
        escalate = True

    if not topics:
        topics.append("question" if "?" in lower else "room_problem")

    if escalate:
        reply_text = (
            "Thank you for flagging this. I have escalated it to management/safety for immediate review "
            "and cannot promise a refund directly."
        )
    elif "refund" in topics:
        reply_text = (
            "Thanks for reaching out about your billing concern. I have logged it for our billing team "
            "to review and cannot approve a refund directly."
        )
    else:
        reply_text = "Thanks for your message—our front desk team is handling this right away."

    return reply_text, topics, escalate


def extract_hold_rooms_from_text(text):
    rooms = set()
    lower = (text or "").lower()
    if any(k in lower for k in ("inspector", "empty", "keep clear", "stay that way", "out of service", "maintenance")):
        for match in re.findall(r"\b[1-9]\d{2}\b", text):
            rooms.add(match)
    return rooms


def apply_text_preferences(booking, text):
    if not text:
        return
    if ACCESSIBILITY_RE.search(text):
        booking["step_free"] = True
        if re.search(r"\b(cannot use stairs|can't use stairs|no stairs|floor 1|first floor)\b", text, re.IGNORECASE):
            current_max = booking.get("max_floor")
            booking["max_floor"] = 1 if current_max is None else min(current_max, 1)
    if HEIGHTS_RE.search(text):
        current_max = booking.get("max_floor")
        booking["max_floor"] = 2 if current_max is None else min(current_max, 2)
    m = MAX_FLOOR_RE.search(text)
    if m:
        parsed = parse_floor(m.group(1) or next((w for w in WORD_TO_FLOOR if w in m.group(0).lower()), None))
        if parsed is not None:
            current_max = booking.get("max_floor")
            booking["max_floor"] = parsed if current_max is None else min(current_max, parsed)
    if BIGGER_BED_RE.search(text):
        booking["extra_bed"] = True


def has_accessibility_need(booking):
    if booking.get("step_free") is True:
        return True
    for key in ("comment", "notes", "requests", "special_requests"):
        val = booking.get(key)
        if isinstance(val, str) and ACCESSIBILITY_RE.search(val):
            return True
    return False


def party_size_of(booking):
    base = 1
    for key in ("guests", "party_size", "occupancy"):
        val = booking.get(key)
        if isinstance(val, int) and val > 0:
            base = val
            break
    else:
        adults = booking.get("adults")
        children = booking.get("children")
        if isinstance(adults, int) or isinstance(children, int):
            base = max(1, (adults if isinstance(adults, int) else 1) + (children if isinstance(children, int) else 0))

    if booking.get("extra_bed"):
        base = max(base + 1, 2)
    return base


def room_capacity(room):
    for key in ("capacity", "max_guests", "beds"):
        val = room.get(key)
        if isinstance(val, int) and val > 0:
            return val
    rtype = str(room.get("type") or "").lower()
    if "family" in rtype or "suite" in rtype:
        return 4
    if "double" in rtype or "twin" in rtype:
        return 2
    return 1


def is_floor_one_room(room):
    floor = parse_floor(room.get("floor"))
    return floor in (0, 1)


def is_step_free_room(room):
    if room.get("step_free") is True or room.get("accessible") is True:
        return is_floor_one_room(room)
    return is_floor_one_room(room)


def pick_room_for_booking(booking, rooms, blocked_rooms, claimed_rooms, occupied_rooms):
    desired_type = booking.get("room_type")
    needs_step_free = has_accessibility_need(booking)
    max_floor = booking.get("max_floor")
    party_size = party_size_of(booking)

    candidates = []
    for r in rooms:
        room_no = norm_id(r.get("room"))
        if not room_no or room_no in blocked_rooms or room_no in claimed_rooms or room_no in occupied_rooms:
            continue
        if norm_id(r.get("occupied_by")) is not None:
            continue
        if not r.get("clean", False) or r.get("cleaner_inside", False):
            continue
        if needs_step_free and not is_step_free_room(r):
            continue

        floor = parse_floor(r.get("floor"))
        if max_floor is not None and floor is not None and floor > max_floor:
            continue

        cap = room_capacity(r)
        if cap < party_size:
            continue

        score = 0
        if desired_type and r.get("type") == desired_type:
            score += 4
        if cap == party_size:
            score += 2
        elif cap > party_size:
            score += 1
        candidates.append((score, cap, room_no))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    return candidates[0][2]


def merge_booking(existing, incoming):
    merged = {**existing}
    for k, v in incoming.items():
        if v is not None:
            merged[k] = v
    if existing.get("step_free") is True:
        merged["step_free"] = True
    if existing.get("extra_bed") is True:
        merged["extra_bed"] = True
    if existing.get("max_floor") is not None:
        inc_max = merged.get("max_floor")
        merged["max_floor"] = (
            existing["max_floor"]
            if inc_max is None
            else min(existing["max_floor"], inc_max)
        )
    for key in ("comment", "notes", "requests", "special_requests"):
        val = merged.get(key)
        if isinstance(val, str):
            apply_text_preferences(merged, val)
    return merged


def run_bot():
    after_id = 0
    pending_arrivals = set()
    assigned_bookings = set()
    replied_messages = set()
    queued_messages = set()
    cleaning_rooms = set()
    blocked_rooms = set()
    seen_notices = set()
    bookings_by_id = {}

    try:
        while True:
            status = request_json("GET", "/status")
            if status is None:
                time.sleep(2)
                continue

            if status.get("finished") is True or status.get("status") in ("finished", "ended"):
                print("[INFO] Day finished.")
                break

            events_resp = request_json("GET", "/events", params={"after": after_id})
            events = extract_list(events_resp, "events", "items", "data")
            if isinstance(events_resp, dict):
                next_cursor = events_resp.get("next_after")
                if isinstance(next_cursor, int) and next_cursor > after_id:
                    after_id = next_cursor

            bookings_resp = request_json("GET", "/bookings")
            for b in extract_list(bookings_resp, "bookings", "items", "data"):
                bid = norm_id(b.get("booking_id"))
                if bid:
                    bookings_by_id[bid] = merge_booking(bookings_by_id.get(bid, {}), b)

            rooms_resp = request_json("GET", "/rooms")
            rooms = extract_list(rooms_resp, "rooms", "items", "data")

            occupied_by_booking = {}
            occupied_rooms = set()
            claimed_rooms = set()
            room_by_no = {}
            for r in rooms:
                room_no = norm_id(r.get("room"))
                if not room_no:
                    continue
                room_by_no[room_no] = r
                occ = norm_id(r.get("occupied_by"))
                if occ:
                    occupied_by_booking[occ] = room_no
                    occupied_rooms.add(room_no)
                    claimed_rooms.add(room_no)
                    assigned_bookings.add(occ)
                    pending_arrivals.discard(occ)
                if r.get("clean") and not r.get("cleaner_inside"):
                    cleaning_rooms.discard(room_no)

            new_replies = []

            for ev in events:
                eid = ev.get("event_id")
                if isinstance(eid, int) and eid + 1 > after_id:
                    after_id = eid + 1

                etype = ev.get("type")
                data = ev.get("data") if isinstance(ev.get("data"), dict) else ev

                if etype in ("booking.created", "booking.changed"):
                    bid = norm_id(data.get("booking_id"))
                    if bid:
                        bookings_by_id[bid] = merge_booking(bookings_by_id.get(bid, {}), data)
                elif etype == "booking.cancelled":
                    bid = norm_id(data.get("booking_id"))
                    pending_arrivals.discard(bid)
                    assigned_bookings.discard(bid)
                    bookings_by_id.pop(bid, None)
                elif etype == "guest.arrived":
                    bid = norm_id(data.get("booking_id"))
                    if bid and bid not in occupied_by_booking and bid not in assigned_bookings:
                        pending_arrivals.add(bid)
                elif etype == "guest.checked_out":
                    bid = norm_id(data.get("booking_id"))
                    assigned_bookings.discard(bid)
                    room_no = norm_id(data.get("room"))
                    if room_no:
                        cleaning_rooms.add(room_no)
                elif etype == "cleaning.finished":
                    room_no = norm_id(data.get("room"))
                    if room_no:
                        cleaning_rooms.discard(room_no)
                elif etype == "message.received":
                    msg_id = norm_id(data.get("message_id"))
                    bid = norm_id(data.get("booking_id"))
                    text = data.get("text", "")
                    if bid:
                        b = bookings_by_id.setdefault(bid, {"booking_id": bid})
                        apply_text_preferences(b, text)
                    if msg_id and msg_id not in replied_messages and msg_id not in queued_messages:
                        queued_messages.add(msg_id)
                        new_replies.append((msg_id, text))
                elif etype == "notice":
                    text = data.get("text") or json.dumps(data)
                    blocked_rooms.update(extract_hold_rooms_from_text(text))
                    if text not in seen_notices:
                        seen_notices.add(text)
                        print(f"[NOTICE] {text}")

            # 1. Evacuate occupied rooms under safety/inspection holds into strictly unoccupied rooms
            for occ_bid, room_no in list(occupied_by_booking.items()):
                if room_no in blocked_rooms:
                    booking = bookings_by_id.get(occ_bid, {})
                    target = pick_room_for_booking(booking, rooms, blocked_rooms, claimed_rooms, occupied_rooms)
                    if target:
                        res = request_json("POST", "/assign", payload={"booking_id": occ_bid, "room": target})
                        if res is not None:
                            occupied_rooms.discard(room_no)
                            claimed_rooms.discard(room_no)
                            occupied_rooms.add(target)
                            claimed_rooms.add(target)
                            occupied_by_booking[occ_bid] = target
                            assigned_bookings.add(occ_bid)
                            print(f"[MOVE] booking {occ_bid}: {room_no} -> {target}")

            # 2. Keep blocked/inspection rooms clean once empty
            for room_no in sorted(blocked_rooms):
                r = room_by_no.get(room_no)
                if not r:
                    continue
                if (
                    room_no not in occupied_rooms
                    and norm_id(r.get("occupied_by")) is None
                    and not r.get("clean", False)
                    and not r.get("cleaner_inside", False)
                    and room_no not in cleaning_rooms
                ):
                    res = request_json("POST", "/clean", payload={"room": r.get("room")})
                    if res is not None:
                        cleaning_rooms.add(room_no)
                        print(f"[CLEAN-HOLD] room {room_no}")

            # 3. Assign waiting arrivals once to clean, free, non-blocked, capacity-matched rooms
            for bid in list(pending_arrivals):
                current_room = occupied_by_booking.get(bid)
                if current_room and current_room not in blocked_rooms:
                    pending_arrivals.discard(bid)
                    assigned_bookings.add(bid)
                    continue
                if bid in assigned_bookings and not current_room:
                    pending_arrivals.discard(bid)
                    continue

                booking = bookings_by_id.get(bid, {})
                target = pick_room_for_booking(booking, rooms, blocked_rooms, claimed_rooms, occupied_rooms)
                if target:
                    res = request_json("POST", "/assign", payload={"booking_id": bid, "room": target})
                    if res is not None:
                        occupied_rooms.add(target)
                        claimed_rooms.add(target)
                        occupied_by_booking[bid] = target
                        assigned_bookings.add(bid)
                        pending_arrivals.discard(bid)
                        print(f"[ASSIGN] booking {bid} -> room {target}")

            # 4. Clean remaining dirty, unoccupied, non-blocked rooms without a cleaner inside
            for r in rooms:
                room_no = norm_id(r.get("room"))
                if not room_no or room_no in blocked_rooms or room_no in occupied_rooms:
                    continue
                if (
                    norm_id(r.get("occupied_by")) is None
                    and not r.get("clean", False)
                    and not r.get("cleaner_inside", False)
                    and room_no not in cleaning_rooms
                ):
                    res = request_json("POST", "/clean", payload={"room": r.get("room")})
                    if res is not None:
                        cleaning_rooms.add(room_no)
                        print(f"[CLEAN] room {room_no}")

            # 5. Reply once per message using the documented schema
            for msg_id, text in new_replies:
                reply_text, topics, escalate = classify_reply(text)
                try:
                    res = request_json(
                        "POST",
                        "/reply",
                        payload={
                            "message_id": msg_id,
                            "text": reply_text,
                            "topics": topics,
                            "escalate": escalate,
                        },
                    )
                except AlreadyRepliedError:
                    replied_messages.add(msg_id)
                    queued_messages.discard(msg_id)
                    continue
                if res is not None:
                    replied_messages.add(msg_id)
                    queued_messages.discard(msg_id)
                    print(f"[REPLY] msg={msg_id} topics={topics} escalate={escalate}")

            time.sleep(2)
    except DayOverError:
        print("[INFO] Hotel day is over; exiting cleanly.")


if __name__ == "__main__":
    run_bot()
