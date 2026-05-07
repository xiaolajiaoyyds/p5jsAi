import unittest

from filters import strip_p5js_noise, P5jsLeadingFilter, ToolAwareTextBuffer


class StripP5jsNoiseTests(unittest.TestCase):
    def test_empty_string(self):
        self.assertEqual(strip_p5js_noise(""), "")

    def test_plain_text_unchanged(self):
        self.assertEqual(strip_p5js_noise("hello world"), "hello world")

    def test_leading_heading_stripped(self):
        text = "# p5.js 助手\nHere is the answer"
        self.assertEqual(strip_p5js_noise(text), "Here is the answer")

    def test_chinese_greeting_stripped(self):
        text = "\U0001f44b 你好\uff01我是 p5.js 助手\nThe real answer"
        self.assertEqual(strip_p5js_noise(text), "The real answer")

    def test_chinese_hi_greeting_stripped(self):
        text = "Hi\uff01我是 p5.js 助手\nThe answer is 42"
        self.assertEqual(strip_p5js_noise(text), "The answer is 42")


class P5jsLeadingFilterTests(unittest.TestCase):
    def test_short_text_buffered_until_flush(self):
        f = P5jsLeadingFilter()
        result = f.feed("hello world")
        self.assertEqual(result, "")
        self.assertEqual(f.flush(), "hello world")

    def test_long_text_passes_through(self):
        f = P5jsLeadingFilter()
        long_text = "x" * 500
        result = f.feed(long_text)
        self.assertEqual(result, long_text)

    def test_greeting_buffered_then_stripped(self):
        f = P5jsLeadingFilter()
        result = f.feed("# p5.js 助手\n")
        self.assertEqual(result, "")
        result = f.feed("actual content")
        self.assertTrue(result.endswith("actual content"))

    def test_flush_releases_buffer(self):
        f = P5jsLeadingFilter()
        f.feed("some text")
        self.assertEqual(f.flush(), "some text")
        self.assertEqual(f.flush(), "")

    def test_after_flush_passthrough(self):
        f = P5jsLeadingFilter()
        f.flush()  # flush empty
        result = f.feed("hello world")
        self.assertEqual(result, "hello world")
        result = f.feed(" more text")
        self.assertEqual(result, " more text")


class ToolAwareTextBufferTests(unittest.TestCase):
    def test_plain_text_requires_flush(self):
        buf = ToolAwareTextBuffer()
        events = list(buf.feed("hello"))
        self.assertEqual(events, [])
        events = list(buf.flush())
        self.assertEqual(events, [("text", "hello")])

    def test_long_text_yields_partial(self):
        buf = ToolAwareTextBuffer()
        # Text longer than FUNC_CALL_OPEN (16 chars) with no tag will yield partial
        text = "a" * 50
        events = list(buf.feed(text))
        self.assertTrue(len(events) >= 1)
        self.assertEqual(events[0][0], "text")

    def test_tool_block_detected(self):
        buf = ToolAwareTextBuffer()
        input_text = (
            'Some text<function_calls>\n'
            '<invoke name="foo">\n'
            '<parameter name="x">1</parameter>\n'
            '</invoke>\n'
            '</function_calls>tail'
        )
        events = list(buf.feed(input_text))
        # "tail" is too short to be emitted from feed() — need flush
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0][0], "text")
        self.assertEqual(events[0][1], "Some text")
        self.assertEqual(events[1][0], "tool_block")
        self.assertIn("<function_calls>", events[1][1])
        # Flush gets the tail
        tail_events = list(buf.flush())
        self.assertEqual(tail_events, [("text", "tail")])

    def test_partial_tool_block_held(self):
        buf = ToolAwareTextBuffer()
        events = list(buf.feed('Some text<function'))
        # "Some text<function" — "<function" could be start of "<function_calls>"
        # safe = len("Some text<function") - (16-1) = 18 - 15 = 3
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "text")
        self.assertEqual(events[0][1], "Som")

        events2 = list(buf.feed('_calls>\n<invoke name="test">\n<parameter name="p">v</parameter>\n</invoke>\n</function_calls>'))
        # "e text" was held back, then the tool block
        self.assertEqual(len(events2), 2)
        self.assertEqual(events2[0][0], "text")
        self.assertEqual(events2[0][1], "e text")
        self.assertEqual(events2[1][0], "tool_block")

    def test_flush_releases_remaining(self):
        buf = ToolAwareTextBuffer()
        list(buf.feed("leftover"))  # too short to emit from feed
        events = list(buf.flush())
        self.assertEqual(events, [("text", "leftover")])


if __name__ == "__main__":
    unittest.main()
