import unittest

from voicecraft.vcclient import describe_probe


class DescribeProbeTests(unittest.TestCase):
    def test_html_200_is_success_with_page_title(self):
        body = '<!doctype html><html><head><title>Voice Changer Client Demo</title></head><body></body></html>'
        level, title, message = describe_probe(200, body)
        self.assertEqual(level, "ok")
        self.assertEqual(title, "接続成功")
        self.assertIn("Voice Changer Client Demo", message)
        self.assertNotIn("<html", message)

    def test_connection_failure(self):
        level, title, message = describe_probe(None, "Connection refused")
        self.assertEqual(level, "error")
        self.assertIn("Connection refused", message)

    def test_non_2xx_is_warning(self):
        level, title, _ = describe_probe(404, "Not Found")
        self.assertEqual(level, "warning")
        self.assertEqual(title, "HTTP 404")

    def test_non_html_body_is_truncated(self):
        level, _, message = describe_probe(200, "x" * 1000)
        self.assertEqual(level, "ok")
        self.assertIn("…", message)


if __name__ == "__main__":
    unittest.main()
