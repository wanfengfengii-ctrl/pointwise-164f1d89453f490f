from dataclasses import dataclass


RUNNING = 'running'
DELIVERED = 'delivered'
BOUNCED = 'bounced'
INTERRUPTED = 'interrupted'
TERMINAL_STATES = (DELIVERED, BOUNCED, INTERRUPTED)


@dataclass(frozen=True)
class ExcerptAttempt:
    id: int
    issue_id: int
    guide_id: str
    start: int
    end: int
    state: str
    body_started: int
    withdrawal_id: int | None


class ExcerptLedger:
    def __init__(self, connection):
        self.connection = connection

    def create_schema(self):
        self.connection.execute('''CREATE TABLE IF NOT EXISTS excerpt_attempts (
            id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES releases(id),
            guide_id TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('running', 'delivered', 'bounced', 'interrupted')),
            body_started INTEGER NOT NULL DEFAULT 0 CHECK(body_started IN (0, 1)),
            withdrawal_id INTEGER REFERENCES withdrawals(id),
            CHECK (0 <= start AND start < end)
        )''')
        self.connection.execute(
            'CREATE INDEX IF NOT EXISTS excerpt_attempts_state ON excerpt_attempts(state, id)'
        )

    def open_attempt(self, issue_id, guide_id, start, end):
        cursor = self.connection.execute(
            'INSERT INTO excerpt_attempts(issue_id, guide_id, start, end, state) VALUES (?, ?, ?, ?, ?)',
            (issue_id, guide_id, start, end, RUNNING),
        )
        return cursor.lastrowid

    def get(self, attempt_id):
        row = self.connection.execute(
            'SELECT id, issue_id, guide_id, start, end, state, body_started, withdrawal_id '
            'FROM excerpt_attempts WHERE id = ?', (attempt_id,)
        ).fetchone()
        return ExcerptAttempt(*row) if row is not None else None

    def mark_body_started(self, attempt_id):
        self.connection.execute(
            'UPDATE excerpt_attempts SET body_started = 1 WHERE id = ? AND body_started = 0', (attempt_id,)
        )

    def finish(self, attempt_id, state):
        if state not in TERMINAL_STATES:
            raise ValueError('摘读状态须为终态')
        self.connection.execute(
            'UPDATE excerpt_attempts SET state = ? WHERE id = ? AND state = ?', (state, attempt_id, RUNNING)
        )

    def recover_interrupted(self):
        self.connection.execute(
            f"UPDATE excerpt_attempts SET state = '{INTERRUPTED}' WHERE state = '{RUNNING}'"
        )

    def for_withdrawal(self, withdrawal_id):
        rows = self.connection.execute(
            'SELECT id, issue_id, guide_id, start, end, state, body_started, withdrawal_id '
            'FROM excerpt_attempts WHERE withdrawal_id = ? ORDER BY id', (withdrawal_id,)
        )
        return tuple(ExcerptAttempt(*row) for row in rows)

    def link_running(self, withdrawal_id, guide_id, recording_id, start, end):
        '''把仍在途、且任一秒源自撤用区间的摘读登记挂到本笔撤用下。'''
        self.connection.execute('''
            UPDATE excerpt_attempts SET withdrawal_id = ?
            WHERE state = ? AND guide_id = ? AND withdrawal_id IS NULL AND EXISTS (
                SELECT 1 FROM release_sources
                WHERE release_sources.release_id = excerpt_attempts.issue_id
                  AND release_sources.guide_second >= excerpt_attempts.start
                  AND release_sources.guide_second < excerpt_attempts.end
                  AND release_sources.recording_id = ?
                  AND release_sources.source_second >= ?
                  AND release_sources.source_second < ?
            )''', (withdrawal_id, RUNNING, guide_id, recording_id, start, end))

    def has_running_for(self, withdrawal_id):
        row = self.connection.execute(
            'SELECT 1 FROM excerpt_attempts WHERE withdrawal_id = ? AND state = ? LIMIT 1',
            (withdrawal_id, RUNNING),
        ).fetchone()
        return row is not None
