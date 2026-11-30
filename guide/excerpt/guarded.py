'''在首个响应正文字节写出前后执行撤用复查的写出器包装。

试听工作台的普通响应不装弹（armed 为假）时完全透传。摘读路由在生成响应前
装弹：首个非空正文块写出前调用 before_first_body 复查撤用，复查通过后正文
真正落盘，再调用 after_first_body 记录正文已开始写出。before_first_body
抛出 ExcerptBlocked 即按未写出正文处理（409 或断开连接），保证服务端
不可能再写出受限正文。
'''


class ExcerptBlocked(Exception):
    pass


class GuardedBodyWriter:
    def __init__(self, writer):
        self.writer = writer
        self.in_headers = True
        self._armed = False
        self._before_first_body = None
        self._after_first_body = None
        self.body_started = False

    def arm(self, before_first_body, after_first_body=None):
        self._armed = True
        self._before_first_body = before_first_body
        self._after_first_body = after_first_body

    def disarm(self):
        self._armed = False
        self._before_first_body = None
        self._after_first_body = None

    def write(self, data):
        if not self._armed or not data:
            return self.writer.write(data)
        if self.in_headers:
            count = self.writer.write(data)
            if data.endswith(b'\r\n\r\n'):
                self.in_headers = False
            return count
        if not self.body_started:
            # 先复查，再让正文真正写入；任何撤用都在此刻拦住。
            self._before_first_body()
            try:
                count = self.writer.write(data)
            except OSError:
                # 底层写入可能已把字节送入网络：按正文已开始写出处理，不追回。
                self.body_started = True
                if self._after_first_body is not None:
                    self._after_first_body()
                raise
            self.body_started = True
            if self._after_first_body is not None:
                self._after_first_body()
            return count
        return self.writer.write(data)

    def __getattr__(self, name):
        return getattr(self.writer, name)
