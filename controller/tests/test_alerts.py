"""Telegram alert behaviour, with the network call replaced by a fake."""
from docksentinel.alerts import Alerter


def make(token, chat):
    a = Alerter()
    a.token, a.chat = token, chat
    sent = []
    a._telegram = sent.append
    return a, sent


def test_info_is_console_only_by_default():
    a, sent = make("t", "c")
    a.info("routine")
    assert sent == []


def test_info_can_opt_in_to_telegram():
    a, sent = make("t", "c")
    a.info("started", telegram=True)
    assert sent == ["started"]


def test_no_credentials_means_no_telegram():
    a, sent = make(None, None)
    a.info("started", telegram=True)
    assert sent == []


def test_long_messages_are_truncated():
    a, _ = make("t", "c")
    assert len(a._telegram_text("x" * 9000)) <= 4096
