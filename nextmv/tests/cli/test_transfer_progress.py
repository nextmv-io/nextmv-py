import unittest
from unittest.mock import patch

from nextmv.cli import message


class TestTransferProgress(unittest.TestCase):
    def test_without_terminal_prints_message_only(self):
        with (
            patch.object(message.Console, "is_terminal", new=False),
            patch.object(message, "in_progress") as mock_in_progress,
            patch.object(message, "Progress") as mock_progress,
        ):
            with message.transfer_progress("Uploading data...") as callback:
                callback(1, 2)

        mock_in_progress.assert_called_once_with("Uploading data...")
        mock_progress.assert_not_called()

    def test_with_terminal_updates_progress_bar(self):
        with (
            patch.object(message.Console, "is_terminal", new=True),
            patch.object(message, "Progress") as mock_progress,
        ):
            with message.transfer_progress("Uploading data...") as callback:
                callback(5, 10)
                callback(10, 10)

        progress = mock_progress.return_value
        task = progress.add_task.return_value
        progress.update.assert_called_with(task, completed=10, total=10)
        self.assertEqual(progress.update.call_count, 2)
        progress.__enter__.assert_called_once()
        progress.__exit__.assert_called_once()
