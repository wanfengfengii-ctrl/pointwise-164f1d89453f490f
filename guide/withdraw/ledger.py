from dataclasses import dataclass


@dataclass(frozen=True)
class WithdrawalRecord:
    id: int
    guide_id: str
    recording_id: str
    start: int
    end: int


class InvalidWithdrawal(ValueError):
    pass


class WithdrawalLedger:
    def __init__(self, connection):
        self.connection = connection

    def create_schema(self):
        self.connection.execute('''CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY, guide_id TEXT NOT NULL, recording_id TEXT NOT NULL REFERENCES recordings(id),
            start INTEGER NOT NULL, end INTEGER NOT NULL, CHECK (0 <= start AND start < end)
        )''')
        self.connection.execute(
            'CREATE INDEX IF NOT EXISTS withdrawals_by_guide ON withdrawals(guide_id, id)'
        )

    def append(self, guide_id, recording_id, start, end):
        cursor = self.connection.execute(
            'INSERT INTO withdrawals(guide_id, recording_id, start, end) VALUES (?, ?, ?, ?)',
            (guide_id, recording_id, start, end),
        )
        return WithdrawalRecord(cursor.lastrowid, guide_id, recording_id, start, end)

    def get(self, withdrawal_id):
        row = self.connection.execute(
            'SELECT id, guide_id, recording_id, start, end FROM withdrawals WHERE id = ?', (withdrawal_id,)
        ).fetchone()
        return WithdrawalRecord(*row) if row is not None else None

    def for_guide(self, guide_id):
        rows = self.connection.execute(
            'SELECT id, guide_id, recording_id, start, end FROM withdrawals WHERE guide_id = ? ORDER BY id',
            (guide_id,),
        )
        return tuple(WithdrawalRecord(*row) for row in rows)
