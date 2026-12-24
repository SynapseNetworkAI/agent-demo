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

COMMIT;
