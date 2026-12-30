import logging
import hmac
import hashlib
import os
import re
import mimetypes
import httpx
import app.core.mime_types  # noqa: F401  registers .xlsx/.docx/.pptx
from typing import Dict, Any, Optional, Tuple
from urllib.parse import quote, urlsplit
from .base_adapter import PlatformAdapter
from app.services.text_direction import is_rtl, rtl_lines
from app.settings.config import settings

logger = logging.getLogger(__name__)


def _graph_base_url() -> str:
    """Meta Graph API base URL. Overridable via env for sandbox / tests."""
    return os.environ.get("WHATSAPP_GRAPH_BASE_URL", "https://graph.facebook.com/v20.0")


# WhatsApp takes a fixed list of types; of the text ones only text/plain. These
# are plain text, so they are declared as such and keep their own file name.
_SENT_AS_PLAIN_TEXT = {
    "text/csv", "text/tab-separated-values", "text/markdown", "text/html",
    "text/xml", "application/xml", "application/json",
}


def _media_type(file_path: str) -> str:
    """The type to declare to WhatsApp for this file."""
    mime = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    return "text/plain" if mime in _SENT_AS_PLAIN_TEXT else mime


# Markdown link: [label](url) -> capture label and url
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
# Bold-italic: ***text*** -> *_text_* (WhatsApp's bold+italic)
_MD_BOLD_ITALIC_RE = re.compile(r"(?<!\*)\*\*\*(?!\s)((?:[^*\n]|\*(?!\*))+?)(?<!\s)\*\*\*(?!\*)")
# Bold: **text** -> *text* (WhatsApp bold is a single marker). A lone * inside
# the bold text (e.g. "5 * 3") is allowed.
_MD_BOLD_RE = re.compile(r"(?<!\*)\*\*(?!\s)((?:[^*\n]|\*(?!\*))+?)(?<!\s)\*\*(?!\*)")
# Bold: __text__ -> *text*. Not when glued to an identifier, so df.__len__()
# or my__var__x stay as they are.
_MD_BOLD_US_RE = re.compile(r"(?<![\w.])__(?!\s)([^_\n]+?)(?<!\s)__(?![\w(])")
# ATX heading at line start: leading #'s -> bold line
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", re.MULTILINE)
# Markdown table separator row: |---|:--:|---| (must contain a pipe)
_MD_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$|^\|\s*:?-{2,}:?\s*\|$")
# Fenced code block — left untouched (WhatsApp renders ```monospace```).
_CODE_FENCE_RE = re.compile(r"(```[\s\S]*?```)")
# Doc-embed placeholders ({{viz:<id>}}, {{image:<id>}}): these embed a live chart
# or image in a web/PDF document. WhatsApp has nowhere to render them, so the
# agent occasionally leaks the raw token into a chat reply — strip it (and the
# whitespace it sat on) so the user never sees "{{viz:...}}".
_DOC_PLACEHOLDER_RE = re.compile(r"[ \t]*\{\{\s*(?:viz|image|cite)\s*:[^}]*\}\}[ \t]*")
# 3+ newlines (e.g. left by a removed placeholder on its own line) -> one blank line.
_EXTRA_BLANKS_RE = re.compile(r"\n{3,}")


def _flatten_markdown_tables(text: str) -> str:
    """Turn markdown tables into plain lines WhatsApp can show.

    A markdown table (``| a | b |`` rows with a ``|---|---|`` separator)
    renders as a wall of literal pipes and dashes on WhatsApp. Only a real
    table is touched: a run of 2+ consecutive lines starting with ``|`` that
    includes a separator row. In it the separator is dropped and each row is
    collapsed to ``a — b``. Other lines starting with ``|`` are left alone.
    """
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        if not lines[i].strip().startswith("|"):
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].strip().startswith("|"):
            j += 1
        block = lines[i:j]
        if len(block) >= 2 and any(_MD_TABLE_SEP_RE.match(l.strip()) for l in block):
            for line in block:
                s = line.strip()
                if _MD_TABLE_SEP_RE.match(s):
                    continue  # drop the |---|---| divider
                cells = [c.strip() for c in s.strip("|").split("|")]
                out.append(" — ".join(c for c in cells if c))
        else:
            out.extend(block)
        i = j
    return "\n".join(out)


def _convert_prose(text: str) -> str:
    text = _DOC_PLACEHOLDER_RE.sub("", text)
    text = _MD_LINK_RE.sub(lambda m: f"{m.group(1)}: {m.group(2)}", text)
    text = _flatten_markdown_tables(text)
    text = _MD_HEADING_RE.sub(lambda m: f"*{m.group(1).strip()}*" if m.group(1).strip() else "", text)
    text = _MD_BOLD_ITALIC_RE.sub(r"*_\1_*", text)
    text = _MD_BOLD_RE.sub(r"*\1*", text)
    text = _MD_BOLD_US_RE.sub(r"*\1*", text)
    text = _EXTRA_BLANKS_RE.sub("\n\n", text)
    return text


def markdown_to_whatsapp(text: str) -> str:
    """Convert the agent's markdown into WhatsApp's own text conventions.

    The planner is told to use WhatsApp formatting, but LLM output still slips
    into standard markdown (``**bold**``, ``# headings``, ``[label](url)``,
    tables), which WhatsApp shows as literal characters. This is the safety net
    that normalizes it so the user never sees stray ``**``, ``[]()`` or ``|``:

      ``***x***``            -> ``*_x_*``  (bold + italic)
      ``**x**`` / ``__x__`` -> ``*x*``   (WhatsApp bold is a single ``*``)
      ``# Heading``          -> ``*Heading*``
      ``[label](url)``       -> ``label: url``
      ``| a | b |`` table    -> ``a — b`` lines (divider row dropped)
      ``{{viz:<id>}}``        -> removed (doc-only embed; nothing to render here)

    Text inside ```fenced``` code blocks is never changed. Bullet lines
    (``- item``) are left as-is in a left-to-right message; a mostly
    Hebrew/Arabic one is laid out right to left (see text_direction.rtl_lines).
    """
    if not text:
        return text
    parts = _CODE_FENCE_RE.split(text)
    # split() with a capture group puts code blocks at odd indexes.
    out = "".join(p if i % 2 else _convert_prose(p) for i, p in enumerate(parts))
    return rtl_lines(out) if is_rtl("".join(parts[::2])) else out


# What the agent can do with an inbound message (message_kind).
TEXT = "text"
IMAGE = "image"
AUDIO = "audio"              # a voice message, transcribed before the agent reads it
UNSUPPORTED = "unsupported"  # tell the person we can't read it
IGNORED = "ignored"          # reactions, stickers, system notices: no answer

# Formats every vision model accepts.
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
# Audio the transcription API reads, and the extension that names each format
# to it. WhatsApp voice messages are OGG/Opus; AAC and AMR files are not read.
AUDIO_EXTENSIONS = {"audio/ogg": "ogg", "audio/opus": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a"}
_UNSUPPORTED_TYPES = {"audio", "video", "document", "location", "contacts"}

MEDIA_TIMEOUT_SECONDS = 30.0
# Meta caps photos at 5 MB, but a picture sent "as a file" can be larger.
MAX_MEDIA_BYTES = 20 * 1024 * 1024
_META_HOSTS = ("facebook.com", "fbsbx.com", "fbcdn.net", "whatsapp.net")


def audio_extension(mime_type: Optional[str]) -> Optional[str]:
    """The file extension for an audio type such as ``audio/ogg; codecs=opus``,
    or None when it is not one we can transcribe."""
    return AUDIO_EXTENSIONS.get((mime_type or "").split(";")[0].strip().lower())


def message_kind(msg: Dict[str, Any]) -> str:
    msg_type = msg.get("type")
    if msg_type in ("text", "image"):
        return msg_type
    if msg_type == "audio" and audio_extension((msg.get("audio") or {}).get("mime_type")):
        return AUDIO
    # A picture sent "as a file" (often a screenshot, to keep its quality).
    if msg_type == "document" and (msg.get("document") or {}).get("mime_type") in IMAGE_TYPES:
        return IMAGE
    return UNSUPPORTED if msg_type in _UNSUPPORTED_TYPES else IGNORED


def _is_meta_url(url: str) -> bool:
    """The access token goes with the download, so only to Meta (or to the
    sandbox that WHATSAPP_GRAPH_BASE_URL points at)."""
    target, graph = urlsplit(url), urlsplit(_graph_base_url())
    if (target.scheme, target.netloc) == (graph.scheme, graph.netloc):
        return True
    host = target.hostname or ""
    return target.scheme == "https" and any(host == h or host.endswith("." + h) for h in _META_HOSTS)


async def _read_capped(client: httpx.AsyncClient, url: str, headers: Dict[str, str]) -> Optional[bytes]:
    """The response body, or None when it is over MAX_MEDIA_BYTES."""
    async with client.stream("GET", url, headers=headers) as resp:
        resp.raise_for_status()
        content = bytearray()
        async for chunk in resp.aiter_bytes():
            content += chunk
            if len(content) > MAX_MEDIA_BYTES:
                return None
    return bytes(content)


def _image_type(content: bytes) -> Optional[str]:
    """The image's type from its first bytes: a mislabeled file would fail
    the whole run at the model provider."""
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


class WhatsAppAdapter(PlatformAdapter):
    """WhatsApp Cloud API platform adapter.

    Mirrors SlackAdapter's surface area so the ExternalPlatformManager and
    notification pipeline can drive it unchanged.

    Threading model: WhatsApp has no native thread_ts. We use the *original*
    inbound message id as the conversational root and stamp it onto
    Completion.external_thread_ts. All outbound replies set
    `context.message_id = <root>` so the WhatsApp UI shows quoted replies
    chained to the root message.
    """

    def __init__(self, platform):
        super().__init__(platform)

    # ---------- helpers ----------

    def _phone_number_id(self) -> Optional[str]:
        return (self.credentials or {}).get("phone_number_id") or (
            self.config or {}
        ).get("phone_number_id")

    def _access_token(self) -> Optional[str]:
        return (self.credentials or {}).get("access_token")

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token()}",
            "Content-Type": "application/json",
        }

    async def _post_message_status(self, payload: Dict[str, Any]) -> Optional[int]:
        """POST to /messages; the HTTP status, or None when it never got one."""
        phone_number_id = self._phone_number_id()
        if not phone_number_id or not self._access_token():
            logger.info("WhatsApp: missing phone_number_id or access_token")
            return None
        url = f"{_graph_base_url()}/{phone_number_id}/messages"
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, headers=self._auth_headers(), json=payload)
        except Exception as e:
            logger.info(f"Error posting WhatsApp message: {e}")
            return None
        if resp.status_code == 200:
            # A message (not a reaction or read receipt) dismisses the
            # "typing…" indicator on WhatsApp; let it come back shortly if
            # a run is still going.
            if payload.get("to") and payload.get("type") not in (None, "reaction"):
                from . import whatsapp_typing
                whatsapp_typing.note_outbound(phone_number_id, payload["to"])
        else:
            logger.info(f"WhatsApp API error: {resp.status_code} - {resp.text}")
        return resp.status_code

    async def _post_message(self, payload: Dict[str, Any]) -> bool:
        return await self._post_message_status(payload) == 200

    # ---------- PlatformAdapter interface ----------

    async def process_incoming_message(self, event_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Parse a WhatsApp Cloud API webhook payload.

        Expected shape:
          {"object":"whatsapp_business_account",
           "entry":[{"id":"<waba_id>",
                     "changes":[{"field":"messages",
                                 "value":{"metadata":{"phone_number_id":"...","display_phone_number":"..."},
                                          "contacts":[{"wa_id":"...","profile":{"name":"..."}}],
                                          "messages":[{"from":"...","id":"wamid...",
                                                       "timestamp":"...","type":"text",
                                                       "text":{"body":"hi"},
                                                       "context":{"id":"wamid_parent"}}]}}]}]}

        Photos are returned as ``media`` references (see ``download_media``),
        voice messages as ``audio`` references (see ``download_audio``);
        message types the agent can't read as ``unsupported_types``. Returns
        None when there is nothing to answer (statuses, reactions, stickers).
        """
        try:
            entry = (event_data.get("entry") or [{}])[0]
            change = (entry.get("changes") or [{}])[0]
            value = change.get("value") or {}
            messages = value.get("messages") or []
            if not messages:
                # Status-only payload (delivered/read) or empty
                return None
            # Usually one message; several when photos sent together were
            # grouped (whatsapp_inbound_buffer). They read as one message:
            # captions and texts joined in order, all photos attached.
            texts, media, audio, unsupported = [], [], [], []
            for m in messages:
                kind = message_kind(m)
                if kind == TEXT:
                    texts.append((m.get("text") or {}).get("body", ""))
                elif kind == IMAGE:
                    item = m.get(m["type"]) or {}
                    texts.append(item.get("caption") or "")
                    media.append({"id": item.get("id"), "mime_type": item.get("mime_type")})
                elif kind == AUDIO:
                    item = m.get("audio") or {}
                    audio.append({"id": item.get("id"), "mime_type": item.get("mime_type")})
                elif kind == UNSUPPORTED:
                    unsupported.append(m.get("type"))
            text = "\n".join(t for t in texts if t)
            if not text and not media and not audio and not unsupported:
                return None

            # The newest message carries the reactions and "typing…".
            msg = messages[-1]
            wa_id = msg.get("from")
            message_id = msg.get("id")
            context_id = (msg.get("context") or {}).get("id")

            # Threading: if user replied to a previous message, use that id as
            # thread root; otherwise this message starts a new thread.
            is_thread_reply = bool(context_id)
            effective_thread = context_id if is_thread_reply else message_id

            # Populate contact name if present (WhatsApp has no user-info API)
            contacts = value.get("contacts") or []
            profile_name = None
            if contacts:
                profile_name = (contacts[0].get("profile") or {}).get("name")
            if profile_name:
                # stash on adapter for get_user_info()
                self._last_profile_name = profile_name

            metadata = value.get("metadata") or {}

            return {
                "platform_type": "whatsapp",
                "external_user_id": wa_id,
                "external_message_id": message_id,
                # WhatsApp has no channels — the wa_id *is* the DM address.
                "channel_id": wa_id,
                "channel_type": "im",
                "message_text": text,
                "media": media,
                "audio": audio,
                "unsupported_types": unsupported,
                "message_type": "message",
                "timestamp": msg.get("timestamp"),
                "phone_number_id": metadata.get("phone_number_id"),
                # Thread context
                "thread_ts": effective_thread,
                "message_ts": message_id,
                "is_thread_reply": is_thread_reply,
                "profile_name": profile_name,
            }
        except Exception as e:
            logger.info(f"Error processing WhatsApp message: {e}")
            return None

    async def send_response(self, message_data: Dict[str, Any]) -> bool:
        """Send a text message via WhatsApp Cloud API."""
        to = message_data.get("channel") or message_data.get("channel_id") or message_data.get("to")
        text = message_data.get("text") or message_data.get("content") or ""
        if not to or not text:
            logger.info("WhatsApp: send_response missing 'to' or 'text'")
            return False

        # Normalize markdown the agent may emit into WhatsApp's own conventions
        # (so **bold**, # headings and [label](url) don't show as literal text).
        text = markdown_to_whatsapp(text)

        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": text[:4096], "preview_url": False},
        }
        # Intentionally NOT setting `context.message_id`: quoting the root inbound
        # message on every outbound reply made WhatsApp re-quote the user's
        # original prompt above each of the (multiple) reply messages, which reads
        # as repetitive clutter. Report/thread association is tracked server-side
        # via Completion.external_thread_ts, not via the WhatsApp quote, so
        # dropping the quote is purely cosmetic.
        return await self._post_message(payload)

    async def get_user_info(self, external_user_id: str, conversation_id: Optional[str] = None) -> Dict[str, Any]:
        """WhatsApp Cloud API does not expose a user-info endpoint.

        We return whatever profile name we captured from the last inbound
        event (if any). Email is never available.
        """
        name = getattr(self, "_last_profile_name", None)
        return {
            "id": external_user_id,
            "name": name,
            "email": None,
            "real_name": name,
        }

    async def verify_webhook_signature(
        self, request_body: bytes, signature: str, timestamp: str
    ) -> bool:
        """Verify X-Hub-Signature-256 HMAC-SHA256 header from Meta."""
        try:
            app_secret = (self.credentials or {}).get("app_secret")
            if not app_secret or not signature:
                return False
            expected = "sha256=" + hmac.new(
                app_secret.encode("utf-8"),
                request_body,
                hashlib.sha256,
            ).hexdigest()
            return hmac.compare_digest(expected, signature)
        except Exception as e:
            logger.info(f"Error verifying WhatsApp signature: {e}")
            return False

    async def send_verification_message(self, channel_id: str, email: str, token: str, reverify: bool = False) -> bool:
        base_url = settings.bow_config.base_url
        verification_url = f"{base_url}/settings/integrations/verify/{token}"
        if reverify:
            text = (
                "Please sign in again\n\n"
                "For your security, confirm your account to keep chatting. "
                f"Open this link (it works for 1 hour):\n{verification_url}"
            )
        else:
            text = (
                "Account Verification Required\n\n"
                "To start using this bot, please verify your account by opening "
                f"this link (it works for 1 hour):\n{verification_url}"
            )
        return await self.send_response({"to": channel_id, "text": text})

    # ---------- convenience methods used by the manager / notification pipeline ----------

    async def add_reaction(self, channel_id: str, timestamp: str, emoji: str) -> bool:
        """Add a reaction to a WhatsApp message.

        `emoji` is a Slack emoji name (e.g. "eyes"). We map common names to
        unicode so the SlackAdapter-driven flow works transparently.
        """
        emoji_char = _SLACK_EMOJI_MAP.get(emoji, emoji)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": channel_id,
            "type": "reaction",
            "reaction": {"message_id": timestamp, "emoji": emoji_char},
        }
        return await self._post_message(payload)

    async def remove_reaction(self, channel_id: str, timestamp: str, emoji: str) -> bool:
        """Remove a reaction (Cloud API convention: empty emoji string)."""
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": channel_id,
            "type": "reaction",
            "reaction": {"message_id": timestamp, "emoji": ""},
        }
        return await self._post_message(payload)

    def phone_number_id(self) -> Optional[str]:
        """The business number this adapter sends from."""
        return self._phone_number_id()

    async def send_typing_indicator(self, message_id: str) -> str:
        """Show "typing…" to the user who sent ``message_id``.

        WhatsApp couples the indicator to a read receipt, so this also marks
        that message (and earlier ones in the chat) as read — blue ticks.
        Meta dismisses it when we send a message or after 25 seconds.

        Returns ``whatsapp_typing.SENT``, ``REFUSED`` (a 4xx other than 429:
        WhatsApp won't take it — stop asking) or ``TRANSIENT`` (no answer,
        429 or 5xx: worth trying again).
        """
        from . import whatsapp_typing
        if not message_id:
            return whatsapp_typing.REFUSED
        status = await self._post_message_status({
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
            "typing_indicator": {"type": "text"},
        })
        if status == 200:
            return whatsapp_typing.SENT
        if status is not None and 400 <= status < 500 and status != 429:
            return whatsapp_typing.REFUSED
        return whatsapp_typing.TRANSIENT

    async def send_dm(self, user_id: str, text: str) -> bool:
        return await self.send_response({"to": user_id, "text": text})

    async def send_dm_in_thread(
        self,
        user_id: str,
        text: str,
        thread_ts: str = None,
        channel_id: str = None,
    ) -> bool:
        to = channel_id or user_id
        return await self.send_response({"to": to, "text": text, "thread_ts": thread_ts})

    async def download_media(self, media_id: str) -> Optional[Tuple[bytes, str]]:
        """Fetch a photo the user sent: ``(bytes, content type)``, or None."""
        content = await self._fetch_media(media_id)
        if content is None:
            return None
        content_type = _image_type(content)
        if content_type is None:
            logger.warning("WhatsApp: media is not a JPEG, PNG or WebP image; skipped")
            return None
        return content, content_type

    async def download_audio(self, media_id: str) -> Optional[bytes]:
        """Fetch a voice message the user sent, or None."""
        return await self._fetch_media(media_id)

    async def _fetch_media(self, media_id: str) -> Optional[bytes]:
        """The bytes of something the user sent, or None.

        Meta hands out a short-lived URL per media id (5 minutes), and the
        URL needs our token too. A failed download is retried once with a
        fresh URL, which is what Meta asks for.
        """
        if not media_id or not self._access_token():
            return None
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        async with httpx.AsyncClient(timeout=MEDIA_TIMEOUT_SECONDS) as client:
            for _attempt in range(2):
                try:
                    lookup = await client.get(
                        f"{_graph_base_url()}/{quote(str(media_id), safe='')}", headers=headers,
                    )
                    lookup.raise_for_status()
                    url = lookup.json().get("url") or ""
                    if not _is_meta_url(url):
                        logger.warning("WhatsApp: media URL is not on a Meta host; not sending the token")
                        return None
                    content = await _read_capped(client, url, headers)
                    if content is None:
                        logger.warning("WhatsApp: media is over %d bytes; skipped", MAX_MEDIA_BYTES)
                        return None
                    return content
                except (httpx.HTTPError, ValueError) as e:
                    # The type only: the message can carry the signed URL.
                    logger.warning("WhatsApp: media download failed: %s", type(e).__name__)
        return None

    async def _upload_media(self, file_path: str) -> Optional[str]:
        """Upload media and return its media id."""
        phone_number_id = self._phone_number_id()
        access_token = self._access_token()
        if not phone_number_id or not access_token:
            return None
        if not os.path.exists(file_path):
            logger.info(f"WhatsApp: file not found at {file_path}")
            return None
        mime = _media_type(file_path)
        url = f"{_graph_base_url()}/{phone_number_id}/media"
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                with open(file_path, "rb") as f:
                    files = {
                        "file": (os.path.basename(file_path), f, mime),
                        "messaging_product": (None, "whatsapp"),
                        "type": (None, mime),
                    }
                    resp = await client.post(
                        url,
                        headers={"Authorization": f"Bearer {access_token}"},
                        files=files,
                    )
                if resp.status_code == 200:
                    return resp.json().get("id")
                logger.info(f"WhatsApp media upload failed: {resp.status_code} - {resp.text}")
                return None
        except Exception as e:
            logger.info(f"Error uploading WhatsApp media: {e}")
            return None

    async def send_file_in_thread(
        self,
        user_id: str,
        file_path: str,
        title: str,
        thread_ts: str = None,
        channel_id: str = None,
        filename: str = None,
    ) -> bool:
        """Upload a file and send it as a document/image message.

        ``filename`` is the display name WhatsApp shows on a document bubble.
        The on-disk basename is a storage-safe name (the uploads store prefixes
        a uuid, e.g. ``<uuid>_lease.pdf``), which the recipient should never
        see — so callers pass the clean report filename here; it falls back to
        the basename only when none is given.
        """
        to = channel_id or user_id
        media_id = await self._upload_media(file_path)
        if not media_id:
            return False
        mime = _media_type(file_path)
        is_image = mime.startswith("image/")
        msg_type = "image" if is_image else "document"
        media_obj: Dict[str, Any] = {"id": media_id, "caption": title[:1024]}
        if not is_image:
            media_obj["filename"] = (filename or os.path.basename(file_path))[:240]
        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": msg_type,
            msg_type: media_obj,
        }
        # Don't quote the root prompt (see send_response) — avoids repetitive
        # quoted-reply clutter when several messages/files are sent per answer.
        return await self._post_message(payload)

    async def send_image_in_dm(self, user_id: str, image_path: str, title: str) -> bool:
        return await self.send_file_in_thread(user_id, image_path, title)

    async def send_file_in_dm(self, user_id: str, file_path: str, title: str) -> bool:
        return await self.send_file_in_thread(user_id, file_path, title)


# Minimal mapping so Slack-style emoji names used elsewhere work on WhatsApp.
_SLACK_EMOJI_MAP = {
    "eyes": "\U0001F440",          # 👀
    "white_check_mark": "\u2705",  # ✅
    "x": "\u274C",                 # ❌
    "warning": "\u26A0\ufe0f",     # ⚠️
    "hourglass": "\u23F3",         # ⏳
}
