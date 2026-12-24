-- SQLite 离线初始化。在 agent-core 目录执行以下两条命令。
-- mkdir -p data
-- sqlite3 -bail data/sessions-v2.sqlite3 < sql/schema.sql
-- 可重复执行，保留已有记录。此脚本只补齐缺失的对象，不迁移旧表字段。

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- 一个会话可以有多轮问答，也允许先保存一个空会话。
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY NOT NULL
);

-- position 从 0 开始，在整个会话内递增。每次用户提问产生一个 turn_id，
-- 同轮的所有工具调用和回答共用该 ID。会话级系统消息可以没有 turn_id。
CREATE TABLE IF NOT EXISTS messages (
    session_id  TEXT NOT NULL REFERENCES sessions(session_id),
    position    INTEGER NOT NULL,
    turn_id     TEXT,
    role        TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    text        TEXT NOT NULL,
    call_id     TEXT,  -- 将一次工具请求与对应结果配对
    tool_name   TEXT,
    raw_message TEXT,  -- 模型适配器回放消息需要的原始数据
    PRIMARY KEY (session_id, position)
);

-- 同一轮只有一条用户提问。工具消息和助手消息不受该唯一索引限制。
CREATE UNIQUE INDEX IF NOT EXISTS unique_turn_question
    ON messages(session_id, turn_id)
    WHERE role = 'user' AND turn_id IS NOT NULL;

-- 每个会话和摘要策略只保留最新的检查点，原始消息仍在 messages 中。
CREATE TABLE IF NOT EXISTS context_summaries (
    session_id TEXT NOT NULL,
    policy     TEXT NOT NULL,  -- 模型标识和摘要策略版本
    stop       INTEGER NOT NULL CHECK (stop > 0),  -- 第一条尚未覆盖的原始消息位置
    summary    TEXT NOT NULL,
    digest     TEXT NOT NULL,  -- 原始消息前缀的内容指纹
    version    INTEGER NOT NULL CHECK (version > 0),  -- 防止旧结果覆盖新检查点
    PRIMARY KEY (session_id, policy)
);

-- 以下为任务看板的持久化设计。时间一律用 UTC Unix 毫秒，避免跨时区比较租约。
-- 第 1 版：一张任务卡就是一个工作流实例，run_id 同时作为看板任务编号。
-- 先插入空 sessions 行，再在同一事务内插入任务。普通 CLI 会话不必拥有任务。
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT NOT NULL UNIQUE REFERENCES sessions(session_id),
    submitted_by  TEXT NOT NULL,  -- 由可信服务端确定的提交人
    request_id    TEXT NOT NULL,  -- 同一个提交人重复点击时复用
    title         TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 100),
    criteria      TEXT NOT NULL CHECK (length(trim(criteria)) BETWEEN 1 AND 800),
    kind          TEXT NOT NULL CHECK (kind IN ('新功能', '缺陷修复', '优化', '文档', '测试')),
    priority      TEXT NOT NULL CHECK (priority IN ('高', '中', '低')),
    agent         TEXT NOT NULL CHECK (agent IN ('Code Agent', 'Core Agent', 'Test Agent', 'Docs Agent', 'Ops Agent')),
    repository    TEXT NOT NULL,  -- 受控仓库标识，不接受用户传入任意本地工作目录
    target_branch TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'EXECUTING', 'VERIFYING', 'WAITING_APPROVAL', 'DELIVERING',
        'UNKNOWN', 'BLOCKED', 'READY', 'CANCELLED'
    )),
    version       INTEGER NOT NULL DEFAULT 1 CHECK (version > 0), -- 每次成功变更加一
    retries_left  INTEGER NOT NULL DEFAULT 1 CHECK (retries_left >= 0),
    candidate_sha TEXT,  -- 创建时为空。先保存候选，再切换这里的指针，保留旧候选
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    UNIQUE (submitted_by, request_id),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha),
    CHECK (status NOT IN ('VERIFYING','WAITING_APPROVAL','DELIVERING','UNKNOWN','READY','CANCELLED')
           OR candidate_sha IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS workflow_board ON workflow_runs(status, updated_at DESC, run_id DESC);

-- 同一任务可以有 execute-1、verify-1、execute-2 等多个步骤。
-- 重领同一步时只增加 epoch。修复产生新的步骤、新的 turn_id，继续使用原会话。
CREATE TABLE IF NOT EXISTS workflow_steps (
    run_id      INTEGER NOT NULL REFERENCES workflow_runs(run_id),
    step_id     TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('EXECUTE','VERIFY','DELIVER','RECONCILE')),
    status      TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')),
    owner       TEXT,
    epoch       INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    lease_until INTEGER,  -- 到期时旧票据失效，接管者要取得更大的 epoch
    turn_id     TEXT,     -- 只在调用 engine.run 的步骤记录，不为审批或 Git 查询虚构对话
    error       TEXT,     -- 只保留可展示的脱敏错误
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (run_id, step_id),
    UNIQUE (run_id, turn_id),
    CHECK (turn_id IS NULL OR kind = 'EXECUTE'),
    CHECK ((status = 'RUNNING' AND owner IS NOT NULL AND lease_until IS NOT NULL AND epoch > 0)
        OR (status <> 'RUNNING' AND owner IS NULL AND lease_until IS NULL))
);
CREATE INDEX IF NOT EXISTS workflow_claim ON workflow_steps(status, lease_until, created_at);

-- 候选和报告独立保存。修复产生新提交后，旧报告不能证明新提交已通过。
CREATE TABLE IF NOT EXISTS workflow_candidates (
    run_id        INTEGER NOT NULL,
    candidate_sha TEXT NOT NULL CHECK (length(candidate_sha) IN (40,64) AND candidate_sha NOT GLOB '*[^0-9a-f]*'),
    step_id       TEXT NOT NULL,
    source_branch TEXT NOT NULL,
    diff_ref      TEXT NOT NULL,  -- 受控补丁引用，不能将它直接当作任意文件路径打开
    created_at    INTEGER NOT NULL,
    PRIMARY KEY (run_id, candidate_sha),
    UNIQUE (run_id, step_id),
    FOREIGN KEY (run_id, step_id) REFERENCES workflow_steps(run_id, step_id)
);

CREATE TABLE IF NOT EXISTS workflow_reports (
    report_id     TEXT PRIMARY KEY NOT NULL,
    run_id        INTEGER NOT NULL,
    candidate_sha TEXT NOT NULL,
    verdict       TEXT NOT NULL CHECK (verdict IN ('PASS','FAIL','INCONCLUSIVE')),
    checks_json   TEXT NOT NULL CHECK (json_valid(checks_json) AND json_type(checks_json) = 'array'),
    evidence_ref  TEXT NOT NULL,  -- 独立验收器出具的原始报告引用
    created_at    INTEGER NOT NULL,
    CHECK (verdict <> 'PASS' OR json_array_length(checks_json) > 0),
    UNIQUE (run_id, candidate_sha, report_id, verdict),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha)
);

-- 一次决定只绑定一个任务的一个候选和一份通过报告。相反决定并发时主键只允许一条。
CREATE TABLE IF NOT EXISTS workflow_approvals (
    run_id         INTEGER NOT NULL,
    candidate_sha  TEXT NOT NULL,
    report_id      TEXT NOT NULL,
    report_verdict TEXT NOT NULL DEFAULT 'PASS' CHECK (report_verdict = 'PASS'),
    request_id     TEXT NOT NULL,
    reviewer       TEXT NOT NULL,
    decision       TEXT NOT NULL CHECK (decision IN ('APPROVE','REJECT')),
    comment        TEXT,
    created_at     INTEGER NOT NULL,
    PRIMARY KEY (run_id, candidate_sha),
    UNIQUE (run_id, request_id),
    UNIQUE (run_id, candidate_sha, decision),
    FOREIGN KEY (run_id, candidate_sha, report_id, report_verdict)
        REFERENCES workflow_reports(run_id, candidate_sha, report_id, verdict)
);

-- 落库的是一次业务写入意图。UNKNOWN 时核对同一个 operation_id，不创建第二行。
-- 目标仓库和分支来自不可变的任务输入与候选，只有 APPROVE 的版本才能登记交付。
CREATE TABLE IF NOT EXISTS workflow_operations (
    operation_id  TEXT PRIMARY KEY NOT NULL,
    run_id        INTEGER NOT NULL,
    candidate_sha TEXT NOT NULL,
    decision      TEXT NOT NULL DEFAULT 'APPROVE' CHECK (decision = 'APPROVE'),
    status        TEXT NOT NULL CHECK (status IN ('PENDING','SENDING','UNKNOWN','CONFIRMED','CONFLICT')),
    pr_number     INTEGER CHECK (pr_number > 0),
    pr_url        TEXT,
    remote_sha    TEXT,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    UNIQUE (run_id, candidate_sha),
    FOREIGN KEY (run_id, candidate_sha, decision) REFERENCES workflow_approvals(run_id, candidate_sha, decision),
    CHECK (status <> 'CONFIRMED' OR
          (pr_number IS NOT NULL AND pr_url IS NOT NULL AND remote_sha IS NOT NULL AND remote_sha = candidate_sha))
);

-- 同一事务中写入状态变更和事件。第 1 版保留已投递的行，同时作为看板的事件时间线。
-- seq 为每个任务独立递增的游标。事件 ID 用于消费去重，和 turn_id、call_id 无关。
CREATE TABLE IF NOT EXISTS workflow_outbox (
    event_id      TEXT PRIMARY KEY NOT NULL,
    run_id        INTEGER NOT NULL REFERENCES workflow_runs(run_id),
    seq           INTEGER NOT NULL CHECK (seq > 0),
    event_type    TEXT NOT NULL,  -- 含工作流事件及 SUBMITTED、RECONCILE_REQUESTED 等通知
    run_version   INTEGER NOT NULL CHECK (run_version > 0),
    request_id    TEXT,           -- 仅对需要去重的用户命令填写
    detail        TEXT NOT NULL,  -- 脱敏摘要，不保存原始模型响应、密钥或整段日志
    created_at    INTEGER NOT NULL,
    dispatched_at INTEGER,        -- 为空表示尚未确认投递
    UNIQUE (run_id, seq),
    UNIQUE (run_id, event_type, request_id)
);
CREATE INDEX IF NOT EXISTS workflow_pending_events ON workflow_outbox(created_at)
    WHERE dispatched_at IS NULL;

COMMIT;
