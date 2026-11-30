from guide.withdraw.ledger import WithdrawalLedger


def source_seconds_for_selection(source_map, start, end):
    return tuple(
        (guide_second, recording_id, source_second)
        for guide_second, (recording_id, source_second) in source_map.items()
        if start <= guide_second < end
    )


def blocking_withdrawal(connection, guide_id, source_map, start, end):
    '''摘读任一秒落在同导览某笔撤用的源区间内即受限，返回该笔撤用。'''
    refs = source_seconds_for_selection(source_map, start, end)
    for withdrawal in WithdrawalLedger(connection).for_guide(guide_id):
        for _guide_second, recording_id, source_second in refs:
            if (recording_id == withdrawal.recording_id
                    and withdrawal.start <= source_second < withdrawal.end):
                return withdrawal
    return None


__all__ = ['blocking_withdrawal', 'source_seconds_for_selection']
