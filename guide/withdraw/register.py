from guide.edit.repository import RevisionStore
from guide.excerpt.ledger import ExcerptLedger
from guide.source.catalog import RecordingCatalog, write_transaction
from guide.withdraw.ledger import InvalidWithdrawal, WithdrawalLedger, WithdrawalRecord


def _validate(connection, guide_id, recording_id, start, end):
    if not RevisionStore(connection).has_guide(guide_id):
        raise LookupError('未找到导览')
    duration = RecordingCatalog(connection).duration(recording_id)
    if duration is None:
        raise InvalidWithdrawal(f'未知录音号 {recording_id}')
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= duration:
        raise InvalidWithdrawal(f'源秒区间须为 [0,{duration}) 内的非空整数区间')


def register_withdrawal(connection, guide_id, recording_id, start, end):
    _validate(connection, guide_id, recording_id, start, end)
    with write_transaction(connection):
        record = WithdrawalLedger(connection).append(guide_id, recording_id, start, end)
        ExcerptLedger(connection).link_running(record.id, guide_id, recording_id, start, end)
    return record


def withdrawal_status(connection, withdrawal_id) -> WithdrawalRecord:
    record = WithdrawalLedger(connection).get(withdrawal_id)
    if record is None:
        raise LookupError('未找到撤用号')
    return record
