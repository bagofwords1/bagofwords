"""Right-to-left layout of plain-text chat messages (WhatsApp)."""
import pytest

from app.services import broadcast_engine as eng
from app.services.platform_adapters.whatsapp_adapter import WhatsAppAdapter, markdown_to_whatsapp
from app.services.text_direction import is_rtl, rtl_lines

RLM = "\u200f"
REPLY = (
    "מצאתי **12 הזמנות** של דנה.\n"
    "\n"
    "- **1001**: 01/02/2026, מכולת לדוגמה, 4,410 ₪\n"
    "- **1002**: 01/02/2026, ACME-צפון, סטטוס 2, 9,107 ₪\n"
    "- **Sample Market**: 5"
)


def test_a_hebrew_reply_uses_no_whatsapp_list_and_starts_every_line_right_to_left():
    lines = markdown_to_whatsapp(REPLY).split("\n")
    assert lines == [
        f"{RLM}מצאתי *12 הזמנות* של דנה.",
        "",
        f"{RLM}• *1001*: 01/02/2026, מכולת לדוגמה, 4,410 ₪",
        f"{RLM}• *1002*: 01/02/2026, ACME-צפון, סטטוס 2, 9,107 ₪",
        # A Latin name in a Hebrew list keeps the layout of its neighbours.
        f"{RLM}• *Sample Market*: 5",
    ]


@pytest.mark.parametrize("text", [
    "You have 12 orders.\n\n- *1001*: Corner shop\n- *1002*: ACME",
    "- *1001*: 12\n- *1002*: 15",
    "Customer דנה has 3 open orders this week\n- one",
])
def test_a_left_to_right_reply_is_unchanged(text):
    assert markdown_to_whatsapp(text) == text


def test_numbered_items_start_right_to_left_and_keep_their_number():
    assert rtl_lines("שלום\n1. Sample Market\n2. מכולת").split("\n")[1:] == [
        f"{RLM}1. Sample Market", f"{RLM}2. מכולת"]


def test_a_link_does_not_make_a_hebrew_message_left_to_right():
    url = "https://bow.test/reports/f09af587-65a5-47a2-bb9c-44bb541c4951"
    assert is_rtl(f"הזמנות\n{url}")
    assert rtl_lines(f"הזמנות\n{url}") == f"{RLM}הזמנות\n{url}"


def test_code_is_never_changed():
    code = "```\n- שורה · 1\n  - x\n```"
    assert markdown_to_whatsapp(f"תוצאה:\n{code}\n- סוף") == f"{RLM}תוצאה:\n{code}\n{RLM}• סוף"
    inline = "הערך הוא ```x = 1``` בלבד"
    assert markdown_to_whatsapp(inline) == inline


def test_a_quote_stays_a_quote():
    assert rtl_lines("> ציטוט") == f"> {RLM}ציטוט"


def test_a_broadcast_is_not_marked_again_when_it_is_sent():
    text = eng.whatsapp_text("עדכון", eng.keep_minus_left(f"{REPLY}\n- פער · -36\n> הערה\n-5 יחידות"))
    assert markdown_to_whatsapp(text) == text


@pytest.mark.asyncio
async def test_the_chat_reply_sent_to_whatsapp_is_right_to_left(monkeypatch):
    sent = []

    async def post(self, payload):
        sent.append(payload["text"]["body"])
        return True

    monkeypatch.setattr(WhatsAppAdapter, "_post_message", post)
    adapter = WhatsAppAdapter.__new__(WhatsAppAdapter)
    assert await adapter.send_dm_in_thread("15551234567", REPLY)
    assert sent == [markdown_to_whatsapp(REPLY)]
    assert "\n- " not in sent[0]
