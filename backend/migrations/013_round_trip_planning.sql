-- 往返问句、只追加的推荐版本、单调序号的余位快照与航程时长。

CREATE TABLE ferry_route_durations (
    departure_dock text NOT NULL REFERENCES ferry_docks(code),
    arrival_dock text NOT NULL REFERENCES ferry_docks(code),
    crossing_minutes smallint NOT NULL CHECK (crossing_minutes BETWEEN 1 AND 720),
    PRIMARY KEY (departure_dock, arrival_dock),
    CHECK (departure_dock <> arrival_dock)
);

-- 每个班次的余位按来源序号只增不减地追加；旧序号写入必须被拒绝，
-- 因此晚到的旧余位永远无法覆盖更新后的卖完状态。
CREATE TABLE ferry_sailing_availability (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sailing_code text NOT NULL REFERENCES ferry_sailings(code),
    sequence bigint NOT NULL CHECK (sequence >= 1),
    passenger_space smallint NOT NULL CHECK (passenger_space >= 0),
    cycle_space smallint NOT NULL CHECK (cycle_space >= 0),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    recorded_by bigint NOT NULL REFERENCES users(id),
    UNIQUE (sailing_code, sequence)
);
CREATE INDEX ferry_sailing_availability_latest ON ferry_sailing_availability
    (sailing_code, sequence DESC);

CREATE TABLE ferry_round_trips (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    utterance text NOT NULL CHECK (char_length(utterance) BETWEEN 2 AND 200),
    service_day date NOT NULL,
    context_scope text CHECK (context_scope IN ('bay', 'island')),
    requested_by bigint NOT NULL REFERENCES users(id),
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'clarify', 'ready', 'no_sailing', 'void')),
    interpretation jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ferry_round_trip_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_trip_id bigint NOT NULL REFERENCES ferry_round_trips(id) ON DELETE CASCADE,
    version_no smallint NOT NULL CHECK (version_no >= 1),
    state text NOT NULL CHECK (state IN ('recommended', 'superseded', 'void', 'no_sailing')),
    outbound_sailing text REFERENCES ferry_sailings(code),
    return_sailing text REFERENCES ferry_sailings(code),
    plan jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    voided_at timestamptz,
    voided_reason text,
    UNIQUE (round_trip_id, version_no)
);
CREATE INDEX ferry_round_trip_versions_latest
    ON ferry_round_trip_versions(round_trip_id, version_no DESC);
