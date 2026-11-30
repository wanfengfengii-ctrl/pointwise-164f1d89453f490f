from guide.release.archive import ReleaseArchive


class IssueNotFound(LookupError):
    pass


def read(connection, issue_id):
    if type(issue_id) is not int or not 0 < issue_id < 2**63:
        raise IssueNotFound('未找到访客稿发布号')
    publication = ReleaseArchive(connection).get(issue_id)
    if publication is None or publication.revocable:
        # 可撤用稿不进入普通访客领取入口，摘读在专门页面办理。
        raise IssueNotFound('未找到访客稿发布号')
    return publication
