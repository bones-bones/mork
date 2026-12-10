import os
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiofiles
import discord

import hc_constants
from set_config import SetConfig

if "accept_card" not in sys.modules:
    _stub_accept_card = ModuleType("accept_card")
    _stub_accept_card.promote_from_submissions = AsyncMock()
    sys.modules["accept_card"] = _stub_accept_card

if "is_mork" not in sys.modules:
    _stub_is_mork = ModuleType("is_mork")
    _stub_is_mork.reasonable_card = MagicMock(return_value=False)
    sys.modules["is_mork"] = _stub_is_mork

from submissions.intake_submission import intake_submission_post


def _make_message(author_id: int, size_bytes: int, content: str = "Test Card"):
    attachment = MagicMock()
    attachment.size = size_bytes
    attachment.filename = "card.png"
    attachment.to_file = AsyncMock(return_value=MagicMock())
    attachment.read = AsyncMock(return_value=b"png")

    sent_msg = MagicMock()
    sent_msg.add_reaction = AsyncMock()
    sent_msg.create_thread = AsyncMock()

    channel = MagicMock()
    channel.id = hc_constants.SUBMISSIONS_CHANNEL
    channel.send = AsyncMock(return_value=sent_msg)

    author = MagicMock(spec=discord.Member)
    author.id = author_id
    author.name = "tester"
    author.mention = f"<@{author_id}>"
    author.roles = []

    message = MagicMock()
    message.id = 999
    message.author = author
    message.content = content
    message.attachments = [attachment]
    message.raw_mentions = []
    message.channel = channel
    message.delete = AsyncMock()
    return message


class IntakeSubmissionTimerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.tmpdir.name, "mork-state")
        self.config = SetConfig(
            set_id="TEST",
            card_list_channel=123,
            threshold=10,
            cooldown_hours=22,
        )
        self.discussion_channel = MagicMock()
        self.discussion_channel.send = AsyncMock()
        self.bot = MagicMock()

    def tearDown(self):
        self.tmpdir.cleanup()

    async def test_oversized_file_does_not_record_cooldown_timer(self):
        msg = _make_message(author_id=42, size_bytes=hc_constants.MAX_CARD_IMAGE_BYTES + 1)

        with (
            patch.object(hc_constants, "SUBMISSIONS_STATE_FILE", self.state_file),
            patch("submissions.intake_submission.is_submissions_closed", return_value=False),
            patch(
                "submissions.intake_submission.getSubmissionDiscussionChannel",
                return_value=self.discussion_channel,
            ),
        ):
            await intake_submission_post(msg, self.bot, self.config)

        self.assertFalse(os.path.exists(self.state_file))
        self.discussion_channel.send.assert_awaited_once()
        sent_text = self.discussion_channel.send.call_args.args[0]
        self.assertIn("this file is too big yo", sent_text)
        self.assertIn("petition LLLLLL", sent_text)
        msg.delete.assert_awaited_once()

    async def test_discord_413_does_not_record_cooldown_timer(self):
        msg = _make_message(author_id=42, size_bytes=hc_constants.MAX_CARD_IMAGE_BYTES)
        response = SimpleNamespace(status=413, reason="Payload Too Large")
        msg.channel.send = AsyncMock(
            side_effect=discord.HTTPException(
                response, {"code": 40005, "message": "Request entity too large"}
            )
        )

        with (
            patch.object(hc_constants, "SUBMISSIONS_STATE_FILE", self.state_file),
            patch("submissions.intake_submission.is_submissions_closed", return_value=False),
            patch("submissions.intake_submission.is_admin", return_value=False),
            patch("submissions.intake_submission.reasonable_card", return_value=False),
            patch(
                "submissions.intake_submission.getSubmissionDiscussionChannel",
                return_value=self.discussion_channel,
            ),
        ):
            await intake_submission_post(msg, self.bot, self.config)

        self.assertFalse(os.path.exists(self.state_file))
        self.discussion_channel.send.assert_awaited_once()
        sent_text = self.discussion_channel.send.call_args.args[0]
        self.assertIn("this file is too big yo", sent_text)
        self.assertIn("petition LLLLLL", sent_text)
        msg.delete.assert_awaited_once()

    async def test_valid_submission_records_cooldown_timer(self):
        msg = _make_message(author_id=42, size_bytes=1024)

        with (
            patch.object(hc_constants, "SUBMISSIONS_STATE_FILE", self.state_file),
            patch("submissions.intake_submission.is_submissions_closed", return_value=False),
            patch("submissions.intake_submission.is_admin", return_value=False),
            patch("submissions.intake_submission.reasonable_card", return_value=False),
            patch(
                "submissions.intake_submission.getSubmissionDiscussionChannel",
                return_value=self.discussion_channel,
            ),
        ):
            await intake_submission_post(msg, self.bot, self.config)

        self.assertTrue(os.path.exists(self.state_file))
        async with aiofiles.open(self.state_file, "r") as f:
            content = await f.read()
        self.assertTrue(content.startswith("42—"))
        msg.delete.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
