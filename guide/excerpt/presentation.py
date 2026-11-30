from html import escape
from urllib.parse import urlencode

from guide.excerpt.delivery import ExcerptLine, ExcerptOrder
from guide.excerpt.ledger import ExcerptAttempt
from guide.withdraw.ledger import WithdrawalRecord


def render_excerpt_form(publication=None):
    if publication is None:
        issue_field = '<label>发布号 <input type="number" name="issue" min="1" step="1" required></label>'
        limits = ''
        duration = 0
    else:
        duration = len(publication.subtitles)
        issue_field = (f'<input type="hidden" name="issue" value="{publication.id}">'
                       f'<p>发布号 {publication.id} · {escape(publication.guide_id)} · 共 {duration} 秒</p>')
        limits = (f'<label>开始秒 <input type="number" name="start" min="0" max="{max(0, duration - 1)}" '
                  f'step="1" value="0" required></label>'
                  f'<label>结束秒（不含） <input type="number" name="end" min="1" max="{duration}" '
                  f'step="1" value="1" required></label>')
    disabled = '' if duration else ' disabled'
    return (
        '<h1>访客摘读</h1>'
        '<p>凭可撤用稿发布号选取整数秒区间，区间左闭右开。</p>'
        '<form id="excerpt-form" action="/excerpt" method="get">'
        f'{issue_field}{limits}'
        f'<button type="submit"{disabled}>领取摘读</button></form>'
    )


def render_excerpt(order: ExcerptOrder, lines: tuple[ExcerptLine, ...]):
    rows = ''.join(
        f'<tr data-guide-second="{line.second}"><th scope="row">{line.second}</th>'
        f'<td class="text">{escape(line.text)}</td></tr>'
        for line in lines
    )
    if not rows:
        rows = '<tr><td colspan="2">该区间没有字幕。</td></tr>'
    return (
        f'<h1 data-excerpt-issue="{order.publication.id}" data-attempt="{order.attempt_id}">'
        f'{escape(order.publication.guide_id)} · 访客摘读</h1>'
        f'<p data-selection-start="{order.selection.start}" data-selection-end="{order.selection.end}">'
        f'发布号 {order.publication.id} · 摘读秒 [{order.selection.start}, {order.selection.end})</p>'
        '<table><caption>摘读字幕</caption><thead><tr><th scope="col">导览秒</th>'
        f'<th scope="col">字幕</th></tr></thead><tbody>{rows}</tbody></table>'
        f'<p><a href="/excerpt?{escape(urlencode({"issue": order.publication.id}))}">另选区间</a></p>'
    )


def render_blocked(order_or_none, withdrawal: WithdrawalRecord, *, started):
    if order_or_none is None:
        heading = '<h1 data-blocked="1">摘读受限</h1>'
        attempt = ''
    else:
        order = order_or_none
        heading = (f'<h1 data-blocked="1" data-attempt="{order.attempt_id}" '
                   f'data-excerpt-issue="{order.publication.id}">摘读受限</h1>')
        attempt = (f'<p data-selection-start="{order.selection.start}" '
                   f'data-selection-end="{order.selection.end}"></p>')
    return (
        heading + attempt
        + f'<p role="alert" data-withdrawal="{withdrawal.id}" data-body-started="{1 if started else 0}">'
        f'该摘读含已撤用内容（撤用号 {withdrawal.id}：{escape(withdrawal.recording_id)} '
        f'源秒 [{withdrawal.start}, {withdrawal.end})），本次不交付正文。</p>'
    )


def render_withdrawal_form():
    return (
        '<h1>字幕撤用登记</h1>'
        '<p>按导览、原录音号和源秒区间登记，覆盖该导览先后发布的全部可撤用稿，区间左闭右开。</p>'
        '<form id="withdrawal-form" action="/withdrawals" method="post">'
        '<label>导览 <input type="text" name="guide" required></label>'
        '<label>原录音号 <input type="text" name="recording_id" required></label>'
        '<label>源开始秒 <input type="number" name="start" min="0" step="1" value="0" required></label>'
        '<label>源结束秒（不含） <input type="number" name="end" min="1" step="1" value="1" required></label>'
        '<button type="submit">登记撤用</button></form>'
    )


def render_withdrawal_status(record: WithdrawalRecord, attempts: tuple[ExcerptAttempt, ...], *, pending):
    status = 'pending' if pending else 'complete'
    rows = ''.join(
        f'<tr data-attempt="{item.id}" data-issue="{item.issue_id}" data-state="{item.state}"'
        f' data-body-started="{item.body_started}">'
        f'<td>{item.id}</td><td>{item.issue_id}</td><td>[{item.start}, {item.end})</td>'
        f'<td>{_state_label(item.state)}</td><td>{"已写出" if item.body_started else "未写出"}</td></tr>'
        for item in attempts
    )
    if not rows:
        rows = '<tr><td colspan="5">没有关联的受限摘读。</td></tr>'
    return (
        f'<h1 data-withdrawal="{record.id}" data-status="{status}">撤用号 {record.id} · 撤用进度</h1>'
        f'<p>导览 {escape(record.guide_id)} · 原录音 {escape(record.recording_id)} '
        f'· 源秒 [{record.start}, {record.end})</p>'
        f'<p>状态：<strong data-pending="{1 if pending else 0}">'
        f'{"待完成" if pending else "完成"}</strong></p>'
        '<table><caption>关联受限摘读</caption><thead><tr>'
        '<th scope="col">摘读号</th><th scope="col">发布号</th><th scope="col">区间</th>'
        '<th scope="col">状态</th><th scope="col">正文</th></tr></thead>'
        f'<tbody>{rows}</tbody></table>'
    )


def _state_label(state):
    return {
        'running': '待完成',
        'delivered': '已交付',
        'bounced': '已退回',
        'interrupted': '连接中断',
    }.get(state, state)
