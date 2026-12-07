-- 换线接口：判分线版本、师傅标注的盲验批次，以及“换线+判分”同事务提交的配案。
-- 判分线按版本固化；配案入队时把两态 cutoff 快照进 jobs.payload，
-- worker（含重试）一律按载荷中的版本判两态，不读取当前生效线。

CREATE TABLE scoring_line_versions (
    version text PRIMARY KEY,
    profile text NOT NULL,
    empty_cutoff double precision NOT NULL CHECK (empty_cutoff > 0),
    loaded_cutoff double precision NOT NULL CHECK (loaded_cutoff > 0),
    policy text NOT NULL DEFAULT '',
    is_old boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'active', 'retired')),
    created_by text REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 同一艇型同时只允许一条生效线（换线在一个事务内先退役旧线再激活新线）。
CREATE UNIQUE INDEX scoring_line_active_profile
    ON scoring_line_versions(profile) WHERE status = 'active';

CREATE TABLE blind_batch_pads (
    code text PRIMARY KEY,
    batch text NOT NULL,
    profile text NOT NULL,
    master_label text NOT NULL CHECK (master_label IN ('positive', 'biased')),
    label_note text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE blind_batch_maps (
    pad text NOT NULL REFERENCES blind_batch_pads(code) ON DELETE CASCADE,
    load_state text NOT NULL CHECK (load_state IN ('empty', 'loaded')),
    meter_points double precision[] NOT NULL CHECK (cardinality(meter_points) = 6),
    PRIMARY KEY (pad, load_state)
);

CREATE TABLE line_switch_orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch text NOT NULL,
    profile text NOT NULL,
    version text NOT NULL REFERENCES scoring_line_versions(version),
    action text NOT NULL CHECK (action IN ('switch_and_score', 'keep_old')),
    decision text NOT NULL,
    reason text NOT NULL DEFAULT '',
    wrong_release integer NOT NULL DEFAULT 0 CHECK (wrong_release >= 0),
    wrong_block integer NOT NULL DEFAULT 0 CHECK (wrong_block >= 0),
    job_id bigint REFERENCES jobs(id),
    requested_by text REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

CREATE INDEX line_switch_orders_batch ON line_switch_orders(batch, id);

-- 每次配案判分的逐态残差与过线情况（重试时按 order 幂等覆盖）。
CREATE TABLE line_switch_scores (
    order_id bigint NOT NULL REFERENCES line_switch_orders(id) ON DELETE CASCADE,
    pad text NOT NULL REFERENCES blind_batch_pads(code),
    load_state text NOT NULL CHECK (load_state IN ('empty', 'loaded')),
    residual double precision NOT NULL,
    cutoff double precision NOT NULL,
    passed boolean NOT NULL,
    PRIMARY KEY (order_id, pad, load_state)
);

CREATE TABLE line_switch_pad_decisions (
    order_id bigint NOT NULL REFERENCES line_switch_orders(id) ON DELETE CASCADE,
    pad text NOT NULL REFERENCES blind_batch_pads(code),
    master_label text NOT NULL,
    empty_passed boolean NOT NULL,
    loaded_passed boolean NOT NULL,
    released boolean NOT NULL,
    wrong_kind text CHECK (wrong_kind IN ('release_error', 'block_error')),
    PRIMARY KEY (order_id, pad)
);
