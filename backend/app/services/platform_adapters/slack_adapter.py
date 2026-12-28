import logging
import hmac
import hashlib
import httpx
import os
from typing import Dict, Any, Optional
from .base_adapter import PlatformAdapter

from app.models.organization import Organization  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (connection, dashboard_layout_version, former_names, git_repository …)
from app.settings.config import settings

logger = logging.getLogger(__name__)

class SlackAdapter(PlatformAdapter):
    """Slack platform adapter"""
    
    def __init__(self, platform):
        super().__init__(platform)
        self.bot_user_id = None  # Will be set when needed
    
    async def get_bot_user_id(self) -> str:
        """Get the bot's user ID to filter out bot messages"""
        if self.bot_user_id:
            return self.bot_user_id
        
        try:
            bot_token = self.credentials.get("bot_token")
            if not bot_token:
                return None
            
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    "https://slack.com/api/auth.test",
                    headers={"Authorization": f"Bearer {bot_token}"}
                )
                
                if response.status_code == 200:
                    result = response.json()
                    if result.get("ok"):
                        self.bot_user_id = result.get("user_id")
                        return self.bot_user_id
                
                return None
                
        except Exception as e:
            logger.info(f"Error getting bot user ID: {e}")
            return None
    
    async def process_incoming_message(self, event_data: Dict[str, Any]) -> Dict[str, Any]:
        """Process incoming Slack message or app_mention event"""

        # Extract relevant data from Slack event
        event = event_data.get("event", {})
        event_type = event.get("type")  # 'message' or 'app_mention'

        # Get bot user ID to filter out bot messages
        bot_user_id = await self.get_bot_user_id()

        # Check if this is a bot message
        if event.get("user") == bot_user_id:
            logger.info("Ignoring bot message in adapter")
            return None

        # Extract message timestamp and thread context
        message_ts = event.get("ts")
        thread_ts = event.get("thread_ts")
        channel_id = event.get("channel")

        # For app_mention events, channel_type is not provided - infer it
        # DMs have channel_type='im', channels don't have it in app_mention events
        channel_type = event.get("channel_type")
        if event_type == "app_mention" and not channel_type:
            # app_mention events come from channels, not DMs
            channel_type = "channel"

        # Determine thread context:
        # - If this is a thread reply (thread_ts exists and != ts), use thread_ts
        # - If this is a top-level message, we'll respond in a thread using ts as thread_ts
        is_thread_reply = thread_ts is not None and thread_ts != message_ts
        effective_thread_ts = thread_ts if is_thread_reply else message_ts

        # Per-channel agent routing key: the Slack channel id, but only for real
        # channels — DMs (im) stay unaffected and fall back to the connection
        # default. Distinct from channel_id, which is the reply target.
        routing_channel_id = channel_id if channel_type == "channel" else None

        return {
            "platform_type": "slack",
            "external_user_id": event.get("user"),
            "external_message_id": message_ts,
            "channel_id": channel_id,
            "channel_type": channel_type,
            "routing_channel_id": routing_channel_id,
            "message_text": event.get("text", ""),
            "message_type": event_type,
            "timestamp": message_ts,
            "team_id": event_data.get("team_id"),
            # Thread context
            "thread_ts": effective_thread_ts,
            "message_ts": message_ts,  # Original message ts for reactions
            "is_thread_reply": is_thread_reply
        }
    
    async def send_response(self, message_data: Dict[str, Any]) -> bool:
        """Send response to Slack"""
        
        try:
            bot_token = self.credentials.get("bot_token")
            if not bot_token:
                logger.info("No bot token available")
                return False
            
            # Format message for Slack
            slack_message = {
                "channel": message_data.get("channel") or message_data.get("channel_id"),
                "text": message_data.get("content", "") or message_data.get("text", ""),
            }
            
            # Add thread_ts if provided
            if message_data.get("thread_ts"):
                slack_message["thread_ts"] = message_data.get("thread_ts")
            
            # Add blocks if provided (for rich messages)
            if message_data.get("blocks"):
                slack_message["blocks"] = message_data.get("blocks")
            
            logger.info(f"Sending Slack message: {slack_message}")
            
            # Validate required fields
            if not slack_message["channel"]:
                logger.info("Error: No channel specified")
                return False
            
            if not slack_message["text"] and not slack_message.get("blocks"):
                logger.info("Error: No text or blocks specified")
                return False
            
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    "https://slack.com/api/chat.postMessage",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json"
                    },
                    json=slack_message
                )
                
                logger.info(f"Slack API response status: {response.status_code}")
                
                if response.status_code == 200:
                    result = response.json()
                    logger.info(f"Slack API response: {result}")
                    return result.get("ok", False)
                else:
                    logger.info(f"Slack API error: {response.status_code} - {response.text}")
                    return False
                    
        except httpx.ConnectTimeout:
            logger.info("Slack API connection timeout")
            return False
        except httpx.ReadTimeout:
            logger.info("Slack API read timeout")
            return False
        except Exception as e:
            logger.info(f"Error sending Slack message: {e}")
            return False
    
    async def get_user_info(self, external_user_id: str, conversation_id: Optional[str] = None) -> Dict[str, Any]:
        """Get Slack user information"""
        
        try:
            bot_token = self.credentials.get("bot_token")
            if not bot_token:
                return {}
            
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"https://slack.com/api/users.info?user={external_user_id}",
                    headers={"Authorization": f"Bearer {bot_token}"}
                )
                
                if response.status_code == 200:
                    result = response.json()
                    if result.get("ok"):
                        user_info = result.get("user", {})
                        return {
                            "id": user_info.get("id"),
                            "name": user_info.get("name"),
                            "email": user_info.get("profile", {}).get("email"),
                            "real_name": user_info.get("profile", {}).get("real_name")
                        }
                
                return {}
                
        except Exception as e:
            logger.info(f"Error getting Slack user info: {e}")
            return {}
    
    async def get_channel_info(self, channel_id: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Fetch a Slack channel's human name for the routing UI.

        ``context`` (the processed message dict) is accepted for a uniform
        resolver signature across adapters — Slack needs nothing from it (the
        bot token alone resolves the name), Teams uses it for team id/serviceUrl.

        Inbound ``app_mention``/``message`` events carry only the channel id,
        so channel discovery has nothing to label a channel with. This asks
        Slack once (``conversations.info``) so the panel can show ``#sales``
        instead of ``C0CGJSY1HHS``. Requires the ``channels:read`` scope (and
        ``groups:read`` for private channels). Best-effort: any failure
        (missing scope, bot not in channel) returns ``{}`` and the id stays the
        label — discovery must never break on this.
        """
        try:
            bot_token = self.credentials.get("bot_token")
            if not bot_token:
                return {}

            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"https://slack.com/api/conversations.info?channel={channel_id}",
                    headers={"Authorization": f"Bearer {bot_token}"}
                )

                if response.status_code == 200:
                    result = response.json()
                    if result.get("ok"):
                        ch = result.get("channel", {})
                        name = ch.get("name")
                        return {
                            "id": ch.get("id"),
                            # Store with the leading '#' so the UI reads naturally.
                            "name": f"#{name}" if name else None,
                            "is_private": ch.get("is_private", False),
                        }
                    logger.info(f"get_channel_info not ok for {channel_id}: {result.get('error')}")

                return {}

        except Exception as e:
            logger.info(f"Error getting Slack channel info: {e}")
            return {}

    async def verify_webhook_signature(self, request_body: bytes, signature: str, timestamp: str) -> bool:
        """Verify Slack webhook signature"""
        
        try:
            signing_secret = self.credentials.get("signing_secret")
            if not signing_secret:
                return False
            
            # Create signature
            sig_basestring = f"v0:{timestamp}:{request_body.decode('utf-8')}"
            expected_signature = f"v0={hmac.new(signing_secret.encode(), sig_basestring.encode(), hashlib.sha256).hexdigest()}"
            
            return hmac.compare_digest(expected_signature, signature)
            
        except Exception as e:
            logger.info(f"Error verifying Slack signature: {e}")
            return False
    
    async def send_verification_message(self, channel_id: str, email: str, token: str, reverify: bool = False) -> bool:
        """Send verification message to Slack user"""
        
        try:
            # Use the configured base URL from settings
            base_url = settings.bow_config.base_url
            verification_url = f"{base_url}/settings/integrations/verify/{token}"
            
            message = {
                "channel": channel_id,
                "text": f"To start using this bot, please verify your account by clicking this link: <{verification_url}|Verify Account>",
                "blocks": [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"*Account Verification Required*\n\nTo start using this bot, please click the button below to verify your account: <{verification_url}>"
                        }
                    }
                ]
            }
            
            logger.info(f"Sending verification message to channel {channel_id}")
            logger.info(f"Verification URL: {verification_url}")
            return await self.send_response(message)
            
        except Exception as e:
            logger.info(f"Error sending verification message: {e}")
            return False

    async def _upload_file_v2(self, user_id: str, file_path: str, title: str) -> bool:
        """
        Uploads a file to Slack using the new multi-step process.
        """
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available")
            return False

        if not os.path.exists(file_path):
            logger.info(f"File not found at {file_path}")
            return False

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                # 1. Open a DM channel to get the channel_id
                open_resp = await client.post(
                    "https://slack.com/api/conversations.open",
                    headers={"Authorization": f"Bearer {bot_token}"},
                    json={"users": user_id}
                )
                open_data = open_resp.json()
                if not open_data.get("ok"):
                    logger.info(f"Failed to open DM: {open_data}")
                    return False
                channel_id = open_data["channel"]["id"]

                # 2. Get the upload URL
                file_size = os.path.getsize(file_path)
                file_name = os.path.basename(file_path)
                
                get_url_resp = await client.get(
                    "https://slack.com/api/files.getUploadURLExternal",
                    headers={"Authorization": f"Bearer {bot_token}"},
                    params={"filename": file_name, "length": file_size}
                )
                get_url_data = get_url_resp.json()
                if not get_url_data.get("ok"):
                    logger.info(f"Failed to get upload URL: {get_url_data}")
                    return False
                
                upload_url = get_url_data["upload_url"]
                file_id = get_url_data["file_id"]

                # 3. Upload the file to the provided URL
                with open(file_path, "rb") as f:
                    upload_resp = await client.post(
                        upload_url,
                        content=f.read(),
                        headers={"Content-Type": "application/octet-stream"}
                    )
                
                if upload_resp.status_code != 200:
                    logger.info(f"Failed to upload file to URL. Status: {upload_resp.status_code}, Response: {upload_resp.text}")
                    return False
                
                # 4. Complete the upload
                files_data = [{"id": file_id, "title": title}]
                complete_upload_resp = await client.post(
                    "https://slack.com/api/files.completeUploadExternal",
                    headers={"Authorization": f"Bearer {bot_token}"},
                    json={
                        "files": files_data,
                        "channel_id": channel_id,
                        "initial_comment": title,
                    }
                )

                complete_upload_data = complete_upload_resp.json()
                if not complete_upload_data.get("ok"):
                    logger.info(f"Failed to complete file upload: {complete_upload_data}")
                    return False
                
                return True

        except Exception as e:
            logger.info(f"Error in new file upload process: {e}")
            return False

    async def send_dm(self, user_id: str, text: str) -> bool:
        """
        Open a DM with the user and send a message using send_response.
        """
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available")
            return False

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                # Open a DM channel
                open_resp = await client.post(
                    "https://slack.com/api/conversations.open",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json"
                    },
                    json={"users": user_id}
                )
                open_data = open_resp.json()
                if not open_data.get("ok"):
                    logger.info(f"Failed to open DM: {open_data}")
                    return False
                channel_id = open_data["channel"]["id"]

                # Use your existing send_response method
                return await self.send_response({
                    "channel": channel_id,
                    "text": text, # Fallback for notifications
                    "blocks": [{
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": text
                        }
                    }]
                })
        except Exception as e:
            logger.info(f"Error sending DM: {e}")
            return False

    async def send_dm_with_ts(self, user_id: str, text: str) -> Optional[str]:
        """Send a DM and return the posted message's ts (None on failure).

        Broadcasts store the ts so a reply in that thread is matched back to
        the delivery it answers (docs/design/broadcasts-plan.md §3b).
        """
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            return None
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                headers = {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
                open_data = (await client.post(
                    "https://slack.com/api/conversations.open", headers=headers, json={"users": user_id},
                )).json()
                if not open_data.get("ok"):
                    return None
                channel_id = open_data["channel"]["id"]
                data = (await client.post(
                    "https://slack.com/api/chat.postMessage", headers=headers,
                    json={"channel": channel_id, "text": text,
                          "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}]},
                )).json()
                return data.get("ts") if data.get("ok") else None
        except Exception as e:  # noqa: BLE001
            logger.info(f"Error sending DM: {e}")
            return None

    async def send_image_in_dm(self, user_id: str, image_path: str, title: str) -> bool:
        """
        Sends an image file in a direct message to a user using the new upload method.
        """
        try:
            return await self._upload_file_v2(user_id, image_path, title)
        except Exception as e:
            logger.info(f"Error sending image in DM: {e}")
            return False

    async def send_file_in_dm(self, user_id: str, file_path: str, title: str) -> bool:
        """
        Sends a file attachment in a direct message to a user using the new upload method.
        """
        try:
            return await self._upload_file_v2(user_id, file_path, title)
        except Exception as e:
            logger.info(f"Error sending file in DM: {e}")
            return False

    async def add_reaction(self, channel_id: str, timestamp: str, emoji: str) -> bool:
        """Add an emoji reaction to a message."""
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available for reaction")
            return False

        logger.info(f"Adding reaction '{emoji}' to channel={channel_id}, ts={timestamp}")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    "https://slack.com/api/reactions.add",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "channel": channel_id,
                        "timestamp": timestamp,
                        "name": emoji  # emoji name without colons, e.g., "eyes"
                    }
                )
                result = response.json()
                if not result.get("ok"):
                    # already_reacted is not an error
                    if result.get("error") != "already_reacted":
                        logger.info(f"Failed to add reaction: {result}")
                return result.get("ok", False) or result.get("error") == "already_reacted"
        except Exception as e:
            logger.info(f"Error adding reaction: {e}")
            return False

    async def remove_reaction(self, channel_id: str, timestamp: str, emoji: str) -> bool:
        """Remove an emoji reaction from a message."""
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available")
            return False

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    "https://slack.com/api/reactions.remove",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "channel": channel_id,
                        "timestamp": timestamp,
                        "name": emoji
                    }
                )
                result = response.json()
                if not result.get("ok"):
                    # no_reaction is not an error (reaction already removed or never existed)
                    if result.get("error") != "no_reaction":
                        logger.info(f"Failed to remove reaction: {result}")
                return result.get("ok", False) or result.get("error") == "no_reaction"
        except Exception as e:
            logger.info(f"Error removing reaction: {e}")
            return False

    # ── Agent experience (assistant threads) ─────────────────────────

    async def _assistant_api(self, method: str, payload: dict) -> bool:
        """POST an assistant.threads.* method. Requires the app's Agent
        experience toggle + the assistant:write scope; failures are logged
        and swallowed (the chat flow must never depend on them)."""
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            return False
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(
                    f"https://slack.com/api/{method}",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                result = response.json()
                if not result.get("ok"):
                    logger.info(f"Slack {method} failed: {result.get('error')}")
                return result.get("ok", False)
        except Exception as e:
            logger.info(f"Error calling {method}: {e}")
            return False

    async def set_assistant_status(self, channel_id: str, thread_ts: str, status: str) -> bool:
        """Show the native "is thinking…" line in an assistant thread.
        Auto-clears when the app posts a reply into the thread."""
        return await self._assistant_api(
            "assistant.threads.setStatus",
            {"channel_id": channel_id, "thread_ts": thread_ts, "status": status},
        )

    async def set_suggested_prompts(self, channel_id: str, thread_ts: str = None, prompts: list = None, title: str = None) -> bool:
        """Push clickable conversation starters.

        assistant_view: prompts render inside the assistant thread
        (``thread_ts`` required). agent_view (2026 Agent messaging
        experience): prompts live at the top of the Messages tab and
        ``thread_ts`` is omitted."""
        payload = {
            "channel_id": channel_id,
            "prompts": [{"title": p[:60], "message": p} for p in (prompts or [])[:4]],
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if title:
            payload["title"] = title
        return await self._assistant_api("assistant.threads.setSuggestedPrompts", payload)

    async def set_thread_title(self, channel_id: str, thread_ts: str, title: str) -> bool:
        """Name an assistant thread (shows in the user's thread list)."""
        return await self._assistant_api(
            "assistant.threads.setTitle",
            {"channel_id": channel_id, "thread_ts": thread_ts, "title": title[:80]},
        )

    async def send_dm_in_thread(self, user_id: str, text: str, thread_ts: str = None, channel_id: str = None) -> bool:
        """
        Send a message, optionally in a thread.
        If channel_id is provided, sends directly to that channel (for channel mentions).
        Otherwise, opens a DM with the user.
        If thread_ts is provided, the message will be sent as a reply in that thread.
        """
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available")
            return False

        try:
            # If no channel_id provided, open a DM with the user
            if not channel_id:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    open_resp = await client.post(
                        "https://slack.com/api/conversations.open",
                        headers={
                            "Authorization": f"Bearer {bot_token}",
                            "Content-Type": "application/json"
                        },
                        json={"users": user_id}
                    )
                    open_data = open_resp.json()
                    if not open_data.get("ok"):
                        logger.info(f"Failed to open DM: {open_data}")
                        return False
                    channel_id = open_data["channel"]["id"]

            # Build message payload
            message_data = {
                "channel": channel_id,
                "text": text,
                "blocks": [{
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": text
                    }
                }]
            }

            # Add thread_ts if provided
            if thread_ts:
                message_data["thread_ts"] = thread_ts

            return await self.send_response(message_data)
        except Exception as e:
            logger.info(f"Error sending message in thread: {e}")
            return False

    async def send_file_in_thread(self, user_id: str, file_path: str, title: str, thread_ts: str = None, channel_id: str = None) -> bool:
        """
        Sends a file, optionally in a thread.
        If channel_id is provided, sends directly to that channel (for channel mentions).
        Otherwise, opens a DM with the user.
        """
        bot_token = self.credentials.get("bot_token")
        if not bot_token:
            logger.info("No bot token available")
            return False

        if not os.path.exists(file_path):
            logger.info(f"File not found at {file_path}")
            return False

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                # If no channel_id provided, open a DM with the user
                if not channel_id:
                    open_resp = await client.post(
                        "https://slack.com/api/conversations.open",
                        headers={"Authorization": f"Bearer {bot_token}"},
                        json={"users": user_id}
                    )
                    open_data = open_resp.json()
                    if not open_data.get("ok"):
                        logger.info(f"Failed to open DM: {open_data}")
                        return False
                    channel_id = open_data["channel"]["id"]

                # 2. Get the upload URL
                file_size = os.path.getsize(file_path)
                file_name = os.path.basename(file_path)

                get_url_resp = await client.get(
                    "https://slack.com/api/files.getUploadURLExternal",
                    headers={"Authorization": f"Bearer {bot_token}"},
                    params={"filename": file_name, "length": file_size}
                )
                get_url_data = get_url_resp.json()
                if not get_url_data.get("ok"):
                    logger.info(f"Failed to get upload URL: {get_url_data}")
                    return False

                upload_url = get_url_data["upload_url"]
                file_id = get_url_data["file_id"]

                # 3. Upload the file
                with open(file_path, "rb") as f:
                    upload_resp = await client.post(
                        upload_url,
                        content=f.read(),
                        headers={"Content-Type": "application/octet-stream"}
                    )

                if upload_resp.status_code != 200:
                    logger.info(f"Failed to upload file. Status: {upload_resp.status_code}")
                    return False

                # 4. Complete the upload with thread context
                complete_payload = {
                    "files": [{"id": file_id, "title": title}],
                    "channel_id": channel_id,
                    "initial_comment": title,
                }

                # Add thread_ts if provided
                if thread_ts:
                    complete_payload["thread_ts"] = thread_ts

                complete_upload_resp = await client.post(
                    "https://slack.com/api/files.completeUploadExternal",
                    headers={"Authorization": f"Bearer {bot_token}"},
                    json=complete_payload
                )

                complete_upload_data = complete_upload_resp.json()
                if not complete_upload_data.get("ok"):
                    logger.info(f"Failed to complete file upload: {complete_upload_data}")
                    return False

                return True

        except Exception as e:
            logger.info(f"Error in file upload with thread: {e}")
            return False
