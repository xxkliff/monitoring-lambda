import unittest
from unittest.mock import Mock

if __package__:
    from .chat_ui import chat
else:
    from chat_ui import chat


class ChatScreenTests(unittest.TestCase):
    def test_dialog(self):
        ui = Mock()
        ui.win.getmaxyx.return_value = (24, 80)
        ui.win.get_wch.side_effect = iter("Тест\nЕщё\n\x0cСнова\n\x1b")
        request = Mock(return_value={"answer":"Ответ", "conversation":"id"})
        chat(ui, request)
        calls = request.call_args_list
        self.assertEqual(calls[0].args[2], {"question":"Тест", "conversation":None})
        self.assertEqual(calls[1].args[2]["conversation"], "id")
        self.assertEqual(calls[2].args, ("DELETE","chat/id"))
        self.assertIsNone(calls[3].args[2]["conversation"])
        self.assertEqual(calls[4].args, ("DELETE","chat/id"))
        self.assertIn("Ответ", str(ui.draw.call_args_list))
