import pytest

from parachute.safety import guard
from parachute.screen.actions import Action


def click(reason, **kw):
    return Action("click", x=1, y=1, reason=reason, **kw)


@pytest.mark.parametrize("act,title,asks", [
    (click("click Pay now", risky=True), "Checkout - Zen", True),
    (click("place the order"), "Bike24", True),
    (click("click Jetzt kaufen"), "Shop", True),
    (click("add the Fox 40 fork to the cart", risky=True), "Bike24", False),
    (click("in den Warenkorb legen"), "Shop", False),
    (click("click Send to send the email to Tom"), "Inbox - Outlook", True),
    (click("click Send"), "Inbox - Outlook", True),
    (Action("key", keys="ctrl+enter", reason="send the mail"), "Gmail", True),
    (click("click Send to send the WhatsApp message", risky=True), "WhatsApp", False),
    (Action("key", keys="enter", reason="send the message to Lisa"), "Microsoft Teams", False),
    (click("click Allow to grant camera access"), "Zoom", True),
    (click("click Install"), "Microsoft Store", True),
    (click("accept the cookies (allow all)"), "Bike24", False),
    (click("click Search"), "Bike24", False),
    (click("submit the search form"), "Bike24", False),
    (click("log in to the forum"), "Forum", False),
    (click("move the photos to the Holiday folder"), "File Explorer", False),
    (Action("key", keys="delete", reason="delete the selected files"), "Downloads - File Explorer", True),
    (Action("key", keys="delete", reason="delete the word"), "Notepad", False),
    (Action("type_text", text="hello", reason="type"), "Notepad", False),
])
def test_only_the_big_things_ask(act, title, asks):
    assert bool(guard.risky(act, None, "big", title)) is asks


def test_other_levels_are_unchanged():
    msg = click("click Send to send the WhatsApp message")
    assert guard.risky(msg, None, "important", "WhatsApp")  # important still asks for messages
    assert guard.risky(click("add to cart", risky=True), None, "important", "Shop")
    assert not guard.risky(click("click Pay now"), None, "off", "Shop")


def test_settings_offer_the_big_things_level():
    from parachute import config
    from parachute.gui.settings import PERMISSION

    assert [k for k, _, _ in PERMISSION] == ["big", "important", "strict"]
    cfg = config.from_dict({"safety": {"confirm_level": "big"}})
    assert cfg.safety.confirm_level == "big"
