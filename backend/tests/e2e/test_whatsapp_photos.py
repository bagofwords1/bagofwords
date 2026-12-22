"""Photos sent to the WhatsApp number reach the agent.

The contract: photos sent together (one webhook each) become one question
carrying all of them, with captions and the text typed next to them; photos
are fetched only for people allowed to ask; and nobody is left without an
answer when a message can't be read.

Mocked boundaries: Meta's Graph API (send + media) and the agent run. Webhook,
buffer, identity, files and reports are real.
"""
import asyncio
import hashlib
import hmac
import io
import json
import uuid

import httpx
import pytest
from PIL import Image

from app.services import whatsapp_inbound_buffer as buffer
from app.services.external_platform_service import ExternalPlatformService

GRAPH = "https://graph.facebook.com"
CDN = "https://lookaside.fbsbx.com"


def _png(color="red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, "PNG")
    return out.getvalue()


class FakeMeta:
    """Graph API: media lookup + download, and every message we send."""

    def __init__(self):
        self.media = {}        # id -> bytes
        self.url_for = {}      # id -> URL override
        self.failures = {}     # id -> failed downloads left
        self.downloads = []
        self.tokens_sent_to = set()
        self.sent = []

    def add(self, content=None):
        media_id = uuid.uuid4().hex
        self.media[media_id] = content if content is not None else _png()
        return media_id

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization"):
            self.tokens_sent_to.add(request.url.host)
        if request.method == "POST":
            self.sent.append(json.loads(request.content))
            return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
        media_id = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "graph.facebook.com":
            if media_id not in self.media:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"url": self.url_for.get(media_id, f"{CDN}/{media_id}")})
        self.downloads.append(media_id)
        if self.failures.get(media_id, 0) > 0:
            self.failures[media_id] -= 1
            return httpx.Response(404)
        return httpx.Response(200, content=self.media[media_id])

    @property
    def replies(self):
        return [m["text"]["body"] for m in self.sent if m.get("type") == "text"]


@pytest.fixture
def meta(monkeypatch):
    fake = FakeMeta()
    real_client = httpx.AsyncClient

    def _client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake.handle)
        return real_client(*args, **kwargs)

    from app.services.platform_adapters import whatsapp_adapter
    monkeypatch.setattr(whatsapp_adapter.httpx, "AsyncClient", _client)

    async def _ok(self, access_token, phone_number_id):
        return {"success": True, "info": {"display_phone_number": "+15550000000", "verified_name": "Acme"}}

    monkeypatch.setattr(ExternalPlatformService, "_test_whatsapp_token", _ok)
    return fake


@pytest.fixture
def chat(meta, monkeypatch, create_user, login_user, whoami, test_client):
    """A connected number and a verified person writing to it."""
    from app.routes import whatsapp_webhook

    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    # The flush is a background task, which test_client cancels when the
    # request returns: hold the scheduled flushes and run them on demand.
    scheduled = []

    def _hold(coro, context=None):
        scheduled.append(coro)

    monkeypatch.setattr(buffer, "spawn", _hold)
    monkeypatch.setattr(buffer, "GROUP_SECONDS", 0)

    questions = []

    async def _agent(**kwargs):
        questions.append({
            "report_id": kwargs["report_id"],
            "text": kwargs["completion_data"].prompt.content,
        })

    monkeypatch.setattr(whatsapp_webhook.platform_manager.completion_service, "create_completion", _agent)

    class Chat:
        def __init__(self):
            self.questions = questions
            self.meta = meta
            self.headers = headers
            self.pnid = "PNID_" + uuid.uuid4().hex[:8]
            self.wa_id = "1555" + str(uuid.uuid4().int)[:7]
            r = test_client.post(
                "/api/settings/integrations/whatsapp",
                json={"access_token": "tok", "phone_number_id": self.pnid, "waba_id": "waba-1",
                      "app_secret": "secret", "verify_token": "verify"},
                headers=headers,
            )
            assert r.status_code == 200, r.json()
            self.platform_id = r.json()["id"]

        def verify(self, wa_id=None):
            # Direct DB write: verification completes out-of-band (a link the
            # person opens), which the API can't drive from a test.
            from app.dependencies import async_session_maker
            from app.models.external_user_mapping import ExternalUserMapping

            async def _run():
                async with async_session_maker() as db:
                    db.add(ExternalUserMapping(
                        organization_id=org_id, platform_id=self.platform_id,
                        platform_type="whatsapp", external_user_id=wa_id or self.wa_id,
                        app_user_id=me["id"], is_verified=True,
                    ))
                    await db.commit()

            asyncio.run(_run())

        def send(self, kind, body, *, sent_at=1700000000, message_id=None):
            event = {
                "object": "whatsapp_business_account",
                "entry": [{"id": "waba-1", "changes": [{"field": "messages", "value": {
                    "metadata": {"phone_number_id": self.pnid},
                    "contacts": [{"wa_id": self.wa_id, "profile": {"name": "Dana"}}],
                    "messages": [{
                        "from": self.wa_id, "id": message_id or "wamid." + uuid.uuid4().hex,
                        "timestamp": str(sent_at), "type": kind, kind: body,
                    }],
                }}]}],
            }
            raw = json.dumps(event).encode()
            sig = "sha256=" + hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
            r = test_client.post(
                "/api/settings/integrations/whatsapp/webhook", content=raw,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
            )
            assert r.status_code == 200, r.text

        def photo(self, caption=None, content=None, **kw):
            media_id = self.meta.add(content)
            body = {"id": media_id, "mime_type": "image/png"}
            if caption:
                body["caption"] = caption
            self.send("image", body, **kw)
            return media_id

        def text(self, body, **kw):
            self.send("text", {"body": body}, **kw)

        def settle(self, oldest=None):
            """Let the scheduled flushes run (only the ``oldest`` n, if given),
            all at once: in production they race each other, possibly on
            different workers."""
            async def _run():
                flushes = scheduled[:oldest]
                del scheduled[:len(flushes)]
                await asyncio.gather(*flushes)

            asyncio.run(_run())

        def files(self, report_id):
            r = test_client.get(f"/api/reports/{report_id}/files", headers=headers)
            assert r.status_code == 200, r.text
            return r.json()

    c = Chat()
    c.verify()
    yield c
    for coro in scheduled:
        coro.close()


@pytest.mark.parametrize("count", [1, 2, 5])
def test_photos_sent_together_are_one_question(chat, count):
    for n in range(count):
        chat.photo(caption="How did sales do?" if n == 0 else None, sent_at=1700000000 + n)
    assert chat.questions == []  # waiting for the rest
    chat.settle()

    assert [q["text"] for q in chat.questions] == ["How did sales do?"]
    files = chat.files(chat.questions[0]["report_id"])
    assert len(files) == count
    assert {f["content_type"] for f in files} == {"image/png"}


def test_each_new_photo_restarts_the_wait_up_to_a_limit(chat, monkeypatch):
    for n in range(3):
        chat.photo(caption=f"p{n}", sent_at=1700000000 + n)
    chat.settle(oldest=1)
    assert chat.questions == []  # newer photos are still coming in

    monkeypatch.setattr(buffer, "MAX_WAIT_SECONDS", 0)
    chat.settle(oldest=1)
    assert len(chat.questions) == 1  # waited long enough: everything so far
    chat.settle()
    assert [q["text"].split() for q in chat.questions] == [["p0", "p1", "p2"]]


def test_text_joins_waiting_photos_in_the_order_sent(chat):
    # The webhooks arrive out of order; WhatsApp's timestamps decide.
    chat.photo(caption="second", sent_at=1700000002)
    chat.photo(caption="first", sent_at=1700000001)
    chat.text("third", sent_at=1700000003)
    chat.settle()

    assert [q["text"].split() for q in chat.questions] == [["first", "second", "third"]]
    # The newest message carries the reaction.
    assert len(chat.files(chat.questions[0]["report_id"])) == 2


def test_text_without_photos_is_answered_at_once(chat):
    chat.text("How many orders today?")
    assert [q["text"] for q in chat.questions] == ["How many orders today?"]

    # Also after an earlier group of photos has been handled.
    chat.photo()
    chat.settle()
    chat.text("And yesterday?")
    assert chat.questions[-1]["text"] == "And yesterday?"


def test_photo_without_caption_still_asks_something(chat):
    chat.photo()
    chat.settle()
    assert len(chat.questions) == 1
    assert chat.questions[0]["text"].strip()


def test_different_people_are_not_grouped(chat):
    second = "1666" + str(uuid.uuid4().int)[:7]
    chat.photo(caption="mine")
    chat.wa_id = second
    chat.meta.sent.clear()
    chat.photo(caption="theirs")
    chat.settle()

    # The second person isn't linked to a BOW account: they get the
    # verification message, and nothing of theirs is fetched.
    assert [q["text"] for q in chat.questions] == ["mine"]
    assert len(chat.meta.downloads) == 1
    assert any(m["to"] == second for m in chat.meta.sent if m.get("type") == "text")


def test_redelivered_photo_is_not_asked_twice(chat):
    from app.routes import whatsapp_webhook

    chat.photo(caption="once", message_id="wamid.same")
    # Redelivered to another worker: its in-memory list doesn't know the id.
    whatsapp_webhook.processed_message_ids.clear()
    chat.photo(caption="once", message_id="wamid.same")
    chat.settle()
    whatsapp_webhook.processed_message_ids.clear()
    chat.photo(caption="once", message_id="wamid.same")
    chat.settle()

    assert [q["text"] for q in chat.questions] == ["once"]


def test_picture_sent_as_a_file_is_a_photo(chat):
    media_id = chat.meta.add()
    chat.send("document", {"id": media_id, "mime_type": "image/png",
                           "filename": "screen.png", "caption": "what is this?"})
    chat.settle()
    assert [q["text"] for q in chat.questions] == ["what is this?"]
    assert len(chat.files(chat.questions[0]["report_id"])) == 1


def test_failed_download_is_retried(chat):
    media_id = chat.meta.add()
    chat.meta.failures[media_id] = 1
    chat.send("image", {"id": media_id, "mime_type": "image/png"})
    chat.settle()
    assert len(chat.files(chat.questions[0]["report_id"])) == 1


def test_lone_photo_that_cannot_be_fetched_is_reported_to_the_person(chat):
    chat.send("image", {"id": "gone", "mime_type": "image/png"})
    chat.settle()
    assert chat.questions == []
    assert len(chat.meta.replies) == 1


def test_question_is_still_asked_when_some_photos_fail(chat):
    chat.photo(caption="compare these")
    chat.send("image", {"id": "gone", "mime_type": "image/png"}, sent_at=1700000001)
    chat.settle()
    assert len(chat.questions) == 1
    text = chat.questions[0]["text"]
    assert text.startswith("compare these") and text != "compare these"  # the gap is mentioned
    assert len(chat.files(chat.questions[0]["report_id"])) == 1


@pytest.mark.parametrize("content", [b"<html>error</html>", b"", b"GIF89a...."])
def test_only_real_images_are_kept(chat, content):
    chat.photo(content=content)
    chat.settle()
    assert chat.questions == []
    assert len(chat.meta.replies) == 1


@pytest.mark.parametrize("url", [
    "https://evil.example/x", "http://lookaside.fbsbx.com/x",
    "https://lookaside.fbsbx.com.evil.example/x", "https://notfbsbx.com/x",
])
def test_access_token_is_sent_only_to_meta(chat, url):
    media_id = chat.meta.add()
    chat.meta.url_for[media_id] = url
    chat.meta.tokens_sent_to.clear()
    chat.send("image", {"id": media_id, "mime_type": "image/png"})
    chat.settle()
    assert chat.meta.tokens_sent_to == {"graph.facebook.com"}
    assert chat.questions == []


@pytest.mark.parametrize("kind", ["audio", "video", "document", "location", "contacts"])
def test_unreadable_message_types_get_an_answer(chat, kind):
    chat.send(kind, {"id": "x", "mime_type": "application/octet-stream"})
    chat.settle()
    assert chat.questions == []
    assert len(chat.meta.replies) == 1


@pytest.mark.parametrize("kind", ["reaction", "sticker"])
def test_reactions_and_stickers_stay_silent(chat, kind):
    chat.send(kind, {"id": "x"})
    chat.settle()
    assert chat.questions == []
    assert chat.meta.replies == []


def test_photo_captioned_with_the_new_command_is_a_question(chat):
    chat.photo(caption="new")
    chat.settle()
    assert len(chat.questions) == 1


def test_photos_beyond_the_limit_are_left_out_and_mentioned(chat, monkeypatch):
    from app.services import external_platform_manager
    monkeypatch.setattr(external_platform_manager, "MAX_PHOTOS_PER_MESSAGE", 2)
    for n in range(3):
        chat.photo(caption="look" if n == 0 else None, sent_at=1700000000 + n)
    chat.settle()
    assert len(chat.meta.downloads) == 2
    assert chat.questions[0]["text"] != "look"
    assert len(chat.files(chat.questions[0]["report_id"])) == 2
