"""Pair eligible outbound and return sailings into one recommended round trip.

Selection rules for a same-day round trip:
* both legs are scheduled on the requested day and serve the reversed route;
* each leg still has at least ``passengers`` passenger seats and, when bikes
  are carried, at least ``bicycles`` cycle slots;
* the outbound arrives at least ``minimum_stay_minutes`` before the return
  departs, and the return departs no later than ``return_latest_minute``;
* exactly one plan is returned: the one maximising on-island stay, with
  deterministic tie-breaks.

Availability is read exclusively from the highest sequence snapshot per
sailing. A late snapshot carrying an older sequence number is rejected at
write time (see ``round_trips.record_availability``), so a sold-out return
leg can never be reported as having space again.
"""

from datetime import date


def _has_space(sailing: dict, intent: dict) -> bool:
    if sailing["state"] != "scheduled":
        return False
    if sailing["passenger_space"] < intent["passengers"]:
        return False
    if intent["bicycles"] and sailing["cycle_space"] < intent["bicycles"]:
        return False
    return True


def choose_plan(outbound_rows, return_rows, durations: dict, intent: dict) -> dict | None:
    """Return the single best plan, or ``None`` when no pairing is feasible."""
    outbound = [row for row in outbound_rows if _has_space(row, intent)]
    returning = [row for row in return_rows if _has_space(row, intent)]
    best = None
    for out in outbound:
        crossing = durations.get((out["departure_dock"], out["arrival_dock"]))
        if crossing is None:
            continue
        arrival_minute = out["departure_minute"] + crossing
        earliest_return = arrival_minute + intent["minimum_stay_minutes"]
        for back in returning:
            if back["departure_dock"] != out["arrival_dock"]:
                continue
            if back["arrival_dock"] != out["departure_dock"]:
                continue
            if back["departure_minute"] < earliest_return:
                continue
            if back["departure_minute"] > intent["return_latest_minute"]:
                continue
            stay = back["departure_minute"] - arrival_minute
            candidate = {
                "outbound": out,
                "return": back,
                "outbound_arrival_minute": arrival_minute,
                "stay_minutes": stay,
            }
            if best is None or (
                stay,
                -out["departure_minute"],
                back["departure_minute"],
                out["code"],
                back["code"],
            ) > (
                best["stay_minutes"],
                -best["outbound"]["departure_minute"],
                best["return"]["departure_minute"],
                best["outbound"]["code"],
                best["return"]["code"],
            ):
                best = candidate
    if best is None:
        return None
    return serialize_plan(best, intent)


def serialize_plan(choice: dict, intent: dict) -> dict:
    out, back = choice["outbound"], choice["return"]
    return {
        "passengers": intent["passengers"],
        "bicycles": intent["bicycles"],
        "minimum_stay_minutes": intent["minimum_stay_minutes"],
        "outbound_sailing": out["code"],
        "return_sailing": back["code"],
        "outbound_departure_minute": out["departure_minute"],
        "outbound_arrival_minute": choice["outbound_arrival_minute"],
        "return_departure_minute": back["departure_minute"],
        "return_latest_minute": intent["return_latest_minute"],
        "stay_minutes": choice["stay_minutes"],
        "capacity_observed": {
            "outbound": {
                "passenger_space": out["passenger_space"],
                "cycle_space": out["cycle_space"],
            },
            "return": {
                "passenger_space": back["passenger_space"],
                "cycle_space": back["cycle_space"],
            },
        },
    }


def _latest_space(conn, sailing_day: date, origin: str, destination: str) -> list[dict]:
    """Join each sailing with only its highest-sequence availability snapshot.

    Sailing rows without any snapshot fall back to the static timetable
    numbers so the demo dataset keeps working before feeds arrive.
    """
    return conn.execute(
        """
        SELECT s.code,s.departure_dock,s.arrival_dock,s.departure_minute,s.state,
               COALESCE(a.passenger_space,s.passenger_space) AS passenger_space,
               COALESCE(a.cycle_space,s.cycle_space) AS cycle_space
        FROM ferry_sailings s
        LEFT JOIN LATERAL (
            SELECT passenger_space,cycle_space
            FROM ferry_sailing_availability av
            WHERE av.sailing_code=s.code
            ORDER BY av.sequence DESC LIMIT 1
        ) a ON true
        WHERE s.sailing_day=%s AND s.departure_dock=%s AND s.arrival_dock=%s
        ORDER BY s.departure_minute,s.code
        """,
        (sailing_day, origin, destination),
    ).fetchall()


def build_plan(conn, intent: dict) -> dict | None:
    origin = intent["docks"]["departure"]["selected"]
    destination = intent["docks"]["arrival"]["selected"]
    day = date.fromisoformat(intent["day"])
    outbound_rows = _latest_space(conn, day, origin, destination)
    return_rows = _latest_space(conn, day, destination, origin)
    durations = {
        (row["departure_dock"], row["arrival_dock"]): row["crossing_minutes"]
        for row in conn.execute("SELECT departure_dock,arrival_dock,crossing_minutes FROM ferry_route_durations")
    }
    return choose_plan(outbound_rows, return_rows, durations, intent)
