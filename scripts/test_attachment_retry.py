import unittest

import aiohttp

from utils import attachment_to_file_with_retry


class FakeAttachment:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    async def to_file(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise aiohttp.ClientPayloadError("incomplete payload")
        return "ok-file"


class AttachmentRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_succeeds_after_transient_payload_error(self):
        att = FakeAttachment(failures=2)
        result = await attachment_to_file_with_retry(att, max_attempts=3, base_delay=0)
        self.assertEqual(result, "ok-file")
        self.assertEqual(att.calls, 3)

    async def test_raises_after_exhausting_retries(self):
        att = FakeAttachment(failures=3)
        with self.assertRaises(aiohttp.ClientPayloadError):
            await attachment_to_file_with_retry(att, max_attempts=3, base_delay=0)
        self.assertEqual(att.calls, 3)


if __name__ == "__main__":
    unittest.main()
