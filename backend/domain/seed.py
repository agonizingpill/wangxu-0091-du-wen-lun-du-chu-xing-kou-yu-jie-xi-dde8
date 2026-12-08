"""Deterministic fixture for the fictional South Bay ferry desk."""

from datetime import date

from domain.text_normalization import normalize


def seed(conn):
    docks = (
        ("SOUTH", "南湾渡口", "南湾"),
        ("STONE_E", "石港东码头", "海湾东岸"),
        ("STONE_I", "石港岛码头", "石岛"),
        ("WEST", "白汐客运码头", "海湾西岸"),
    )
    for dock in docks:
        conn.execute(
            """INSERT INTO ferry_docks(code,label,municipality) VALUES (%s,%s,%s)
               ON CONFLICT DO NOTHING""",
            dock,
        )

    day = date(2026, 12, 4)
    sailings = (
        ("SW-E-000", "SOUTH", "STONE_E", day, 470, 28, 0, 4, "scheduled"),
        ("SW-E-081", "SOUTH", "STONE_E", day, 490, 24, 5, 0, "scheduled"),
        ("SW-E-082", "SOUTH", "STONE_E", day, 500, 24, 4, 2, "cancelled"),
        ("SW-E-091", "SOUTH", "STONE_E", day, 550, 0, 4, 0, "scheduled"),
        ("SW-E-132", "SOUTH", "STONE_E", day, 800, 22, 3, 0, "scheduled"),
        ("SW-I-085", "SOUTH", "STONE_I", day, 510, 21, 4, 0, "scheduled"),
        # 当天往返演示：去程早班 + 石港岛回南岸的多档回程，均容纳 3 客 2 车。
        ("SW-I-070", "SOUTH", "STONE_I", day, 420, 20, 6, 0, "scheduled"),
        ("SW-I-090", "SOUTH", "STONE_I", day, 540, 18, 5, 0, "scheduled"),
        ("I-SW-105", "STONE_I", "SOUTH", day, 630, 16, 4, 0, "scheduled"),
        ("I-SW-125", "STONE_I", "SOUTH", day, 750, 14, 3, 0, "scheduled"),
        ("I-SW-150", "STONE_I", "SOUTH", day, 900, 12, 2, 0, "scheduled"),
        ("I-SW-170", "STONE_I", "SOUTH", day, 1020, 10, 4, 0, "scheduled"),
        ("WT-E-094", "WEST", "STONE_E", day, 580, 12, 3, 1, "scheduled"),
        ("E-SW-112", "STONE_E", "SOUTH", day, 680, 35, 10, 0, "scheduled"),
    )
    for sailing in sailings:
        conn.execute(
            """INSERT INTO ferry_sailings(code,departure_dock,arrival_dock,sailing_day,
                        departure_minute,passenger_space,cycle_space,car_space,state)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            sailing,
        )

    # 单程航行时长（分钟），供去程靠岸与回程发船之间的停留计算。
    durations = (
        ("SOUTH", "STONE_E", 45),
        ("STONE_E", "SOUTH", 45),
        ("SOUTH", "STONE_I", 50),
        ("STONE_I", "SOUTH", 50),
        ("WEST", "STONE_E", 40),
        ("STONE_E", "WEST", 40),
    )
    for duration in durations:
        conn.execute(
            """INSERT INTO ferry_route_durations(departure_dock,arrival_dock,crossing_minutes)
               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
            duration,
        )

    for surface, dock, scope in (
        ("南岸", "SOUTH", "shared"),
        ("石港", "STONE_E", "bay"),
        ("石港", "STONE_I", "island"),
        ("石港东", "STONE_E", "shared"),
        ("石港岛", "STONE_I", "shared"),
        ("白汐", "WEST", "shared"),
    ):
        conn.execute(
            """INSERT INTO ferry_aliases(surface,alias_key,dock_code,scope,state,review_reason)
               VALUES (%s,%s,%s,%s,'approved','首班发布词表') ON CONFLICT DO NOTHING""",
            (surface, normalize(surface), dock, scope),
        )

    # 初始余位快照（序号 1）；余位接口之后只接受更大的序号。
    seeded = conn.execute("SELECT code,passenger_space,cycle_space FROM ferry_sailings").fetchall()
    operator = conn.execute("SELECT id FROM users WHERE username='operator'").fetchone()
    if operator is not None:
        for sailing in seeded:
            conn.execute(
                """INSERT INTO ferry_sailing_availability
                       (sailing_code,sequence,passenger_space,cycle_space,recorded_by)
                   VALUES (%s,1,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (sailing["code"], sailing["passenger_space"], sailing["cycle_space"], operator["id"]),
            )
