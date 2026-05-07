from config import P5JS_LEADING_PATTERNS, P5JS_TRAILING_PATTERNS, FUNC_CALL_OPEN, FUNC_CALL_CLOSE


def strip_p5js_noise(text: str) -> str:
    if not text:
        return text
    prev = None
    while prev != text:
        prev = text
        for pat in P5JS_LEADING_PATTERNS:
            text = pat.sub("", text, count=1)
    for pat in P5JS_TRAILING_PATTERNS:
        text = pat.sub("", text)
    return text.strip("\n")


class P5jsLeadingFilter:
    """Buffers the first chunk of plain text and strips p5.js-style greetings before emitting."""

    def __init__(self, max_buffer: int = 400):
        self.buf = ""
        self.flushed = False
        self.max_buffer = max_buffer

    def feed(self, text: str) -> str:
        if self.flushed:
            return text
        self.buf += text
        if len(self.buf) < self.max_buffer and "\n" not in self.buf[-80:]:
            return ""
        cleaned = strip_p5js_noise(self.buf)
        for pat in P5JS_LEADING_PATTERNS:
            cleaned_try = pat.sub("", cleaned, count=1)
            if cleaned_try != cleaned:
                cleaned = cleaned_try
        self.flushed = True
        self.buf = ""
        return cleaned

    def flush(self) -> str:
        if self.flushed:
            return ""
        out = strip_p5js_noise(self.buf)
        self.flushed = True
        self.buf = ""
        return out


class ToolAwareTextBuffer:
    """Splits an incoming text stream into plain text deltas and complete function_calls blocks."""

    def __init__(self):
        self.buf = ""
        self.in_tool = False

    def feed(self, text: str):
        self.buf += text
        while True:
            if not self.in_tool:
                idx = self.buf.find(FUNC_CALL_OPEN)
                if idx == -1:
                    safe = len(self.buf) - (len(FUNC_CALL_OPEN) - 1)
                    if safe > 0:
                        out = self.buf[:safe]
                        self.buf = self.buf[safe:]
                        if out:
                            yield ("text", out)
                    return
                if idx > 0:
                    yield ("text", self.buf[:idx])
                self.buf = self.buf[idx:]
                self.in_tool = True
            else:
                end = self.buf.find(FUNC_CALL_CLOSE)
                if end == -1:
                    return
                end_full = end + len(FUNC_CALL_CLOSE)
                block = self.buf[:end_full]
                self.buf = self.buf[end_full:]
                self.in_tool = False
                yield ("tool_block", block)

    def flush(self):
        if self.buf:
            out = self.buf
            self.buf = ""
            if self.in_tool:
                self.in_tool = False
                yield ("tool_block", out)
            else:
                yield ("text", out)
