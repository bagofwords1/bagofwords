"""In-memory Exchange Web Services provider for tests and sandbox runs.

Speaks the read operations of the EWS SOAP protocol against a small mailbox
model, so the mail connector can be exercised end to end at the HTTP boundary
without an Exchange server. It evaluates what the connector asks for (folder
scope, paging, unread / received restrictions, keyword queries, calendar
windows, free/busy windows) rather than returning canned answers, so a wrong
request produces a wrong result.

Calendar behaviour modelled on the documented server's:

- a ``CalendarView`` FindItem returns the occurrences overlapping
  [StartDate, EndDate), earliest first, at most MaxEntriesReturned of them
  (``IncludesLastItemInRange="false"`` when more exist); it cannot be combined
  with a restriction, a sort or a query, and it refuses properties a FindItem
  cannot return (attendee lists, the body);
- all-day events are stored as midnight to midnight in the organizer's zone,
  reported in UTC (so they start the evening before for a zone east of UTC);
- ``GetUserAvailability`` answers one FreeBusyResponse per mailbox, in request
  order, in the request's time zone, with an error for an address it cannot
  resolve or whose free/busy the caller may not see.

``FakeExchange.handle(body)`` is transport-free: unit tests call it from a
patched ``requests.Session.post``; ``tools/agent/mock_exchange_server.py``
serves it over HTTP with Windows authentication.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

S = "http://schemas.xmlsoap.org/soap/envelope/"
T = "http://schemas.microsoft.com/exchange/services/2006/types"
M = "http://schemas.microsoft.com/exchange/services/2006/messages"
E = "http://schemas.microsoft.com/exchange/services/2006/errors"

READ_OPERATIONS = {"GetFolder", "FindFolder", "FindItem", "GetItem", "GetUserAvailability"}
_ROLES = {
    "inbox": "Inbox", "sentitems": "Sent Items", "deleteditems": "Deleted Items",
    "drafts": "Drafts", "junkemail": "Junk Email",
}


def _t(name: str) -> str:
    return f"{{{T}}}{name}"


def _m(name: str) -> str:
    return f"{{{M}}}{name}"


@dataclass
class Message:
    subject: str
    sender_name: str
    sender_email: str
    received: str  # ISO-8601 UTC, e.g. 2026-10-05T06:00:00Z
    body: str = ""
    is_read: bool = True
    to: List[Tuple[str, str]] = field(default_factory=list)
    cc: List[Tuple[str, str]] = field(default_factory=list)
    attachments: List[str] = field(default_factory=list)
    html: bool = False
    kind: str = "Message"
    id: str = ""
    # Content of the attached files by name; a name without content is served
    # as a small text file.
    files: Dict[str, bytes] = field(default_factory=dict)

    def mime(self) -> bytes:
        """The message as RFC 822, the way Exchange serves ``MimeContent``."""
        import mimetypes
        from email.message import EmailMessage
        from email.utils import format_datetime
        from datetime import datetime, timezone

        out = EmailMessage()
        out["Subject"] = self.subject
        out["From"] = f"{self.sender_name} <{self.sender_email}>"
        if self.to:
            out["To"] = ", ".join(f"{n} <{a}>" for n, a in self.to)
        if self.cc:
            out["Cc"] = ", ".join(f"{n} <{a}>" for n, a in self.cc)
        out["Date"] = format_datetime(
            datetime.strptime(self.received, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
        out.set_content(self.body, subtype="html" if self.html else "plain")
        for name in self.attachments:
            kind = (mimetypes.guess_type(name)[0] or "application/octet-stream").split("/", 1)
            out.add_attachment(self.files.get(name, f"contents of {name}".encode()),
                               maintype=kind[0], subtype=kind[1], filename=name)
        return out.as_bytes()


@dataclass
class CalendarEvent:
    subject: str
    start: str  # ISO-8601 UTC, e.g. 2026-10-05T06:00:00Z
    end: str
    organizer: Tuple[str, str] = ("Dana Levi", "dana@example.com")
    required: List[Tuple[str, str, str]] = field(default_factory=list)  # (name, address, ResponseType)
    optional: List[Tuple[str, str, str]] = field(default_factory=list)
    location: str = ""
    body: str = ""
    free_busy: str = "Busy"         # Free | Tentative | Busy | OOF | WorkingElsewhere
    my_response: str = "Organizer"  # Organizer | Accept | Tentative | Decline | NoResponseReceived
    all_day: bool = False
    cancelled: bool = False
    item_type: str = "Single"       # Single | Occurrence | Exception
    online_url: Optional[str] = None
    id: str = ""


@dataclass
class Folder:
    id: str
    name: str
    parent_id: Optional[str]
    kind: str = "Folder"            # Folder | CalendarFolder | ContactsFolder | SearchFolder
    folder_class: str = "IPF.Note"
    role: Optional[str] = None      # inbox | sentitems | ...
    messages: List[Message] = field(default_factory=list)


class Mailbox:
    """One mailbox: a folder tree under a root, with the well-known folders."""

    def __init__(self, key: str, *, localized: Optional[Dict[str, str]] = None):
        self.key = key
        self.root_id = self._new_id("root")
        self.folders: Dict[str, Folder] = {}
        for role, name in _ROLES.items():
            self.add_folder((localized or {}).get(role, name), role=role)
        self.add_folder("Calendar", kind="CalendarFolder", folder_class="IPF.Appointment", role="calendar")
        self.events: List[CalendarEvent] = []
        self.add_folder("Contacts", kind="ContactsFolder", folder_class="IPF.Contact")

    def _new_id(self, name: str) -> str:
        raw = f"{self.key}|{name}|{len(getattr(self, 'folders', {}))}".encode()
        return "AAMk" + base64.b64encode(raw).decode()

    def add_folder(self, name: str, *, parent: Optional[str] = None, role: Optional[str] = None,
                   kind: str = "Folder", folder_class: str = "IPF.Note") -> Folder:
        parent_id = self.by_path(parent).id if parent else self.root_id
        folder = Folder(id=self._new_id(name), name=name, parent_id=parent_id, kind=kind,
                        folder_class=folder_class, role=role)
        self.folders[folder.id] = folder
        return folder

    def by_role(self, role: str) -> Folder:
        return next(f for f in self.folders.values() if f.role == role)

    def by_path(self, path: str) -> Folder:
        node_parent = self.root_id
        found = None
        for part in path.split("/"):
            found = next(f for f in self.folders.values() if f.parent_id == node_parent and f.name == part)
            node_parent = found.id
        return found

    def add(self, path: str, message: Message) -> Message:
        folder = self.by_path(path)
        raw = f"{self.key}|{folder.id}|{len(folder.messages)}|{message.subject}".encode()
        message.id = "AAMkAD" + base64.b64encode(raw).decode()
        folder.messages.append(message)
        return message

    def add_event(self, event: CalendarEvent) -> CalendarEvent:
        raw = f"{self.key}|cal|{len(self.events)}|{event.subject}".encode()
        event.id = "AAMkADcal" + base64.b64encode(raw).decode()
        self.events.append(event)
        return event

    def descendants(self, folder_id: str) -> List[Folder]:
        out, frontier = [], [folder_id]
        while frontier:
            current = frontier.pop(0)
            children = [f for f in self.folders.values() if f.parent_id == current]
            out.extend(children)
            frontier.extend(c.id for c in children)
        return out


class FakeExchange:
    """A tiny Exchange organization.

    ``own`` is the mailbox of the authenticated identity; ``shared`` are other
    mailboxes addressed by email. Behaviour knobs mirror real server answers.
    """

    def __init__(self):
        self.own = Mailbox("own")
        self.shared: Dict[str, Mailbox] = {}
        #: Addresses the identity may not open at all.
        self.denied: set = set()
        #: Addresses where only the Inbox subtree is visible (folder-level sharing).
        self.inbox_only: set = set()
        #: Folder ids that became unreadable after they were listed.
        self.hidden_folders: set = set()
        #: Refuse a keyword search that names several folders in one request.
        self.reject_multi_folder_search = False
        #: Refuse the newer listing properties (older servers).
        self.reject_listing_extras = False
        #: Answer the next N requests with "server busy".
        self.busy_requests = 0
        self.busy_back_off_ms = 250
        #: Serve the read link the way newer servers do.
        self.web_link_base: Optional[str] = "https://mail.example.com/owa/"
        #: Server-side cap on a page, as a real server applies.
        self.max_page = 1000
        #: Free/busy of people with no mailbox modelled here: address -> [(start, end, BusyType)].
        self.directory: Dict[str, List[Tuple[str, str, str]]] = {}
        #: Addresses whose free/busy this identity may not see.
        self.no_free_busy_access: set = set()
        #: Every operation name received, in order.
        self.operations: List[str] = []
        self.requests: List[ET.Element] = []

    def add_shared(self, address: str, **kwargs) -> Mailbox:
        mailbox = Mailbox(address.lower(), **kwargs)
        self.shared[address.lower()] = mailbox
        return mailbox

    # --------------------------------------------------------------- lookup

    def _mailbox_for(self, node: ET.Element) -> Mailbox:
        address = node.findtext(f"{_t('Mailbox')}/{_t('EmailAddress')}")
        if not address:
            return self.own
        key = address.lower()
        if key not in self.shared:
            raise _Refused("ErrorNonExistentMailbox")
        if key in self.denied:
            # Exchange answers a mailbox the caller has no rights on as "not found".
            raise _Refused("ErrorFolderNotFound")
        return self.shared[key]

    def _all_mailboxes(self) -> List[Mailbox]:
        return [self.own, *self.shared.values()]

    def _folder(self, folder_id: str) -> Tuple[Mailbox, Folder]:
        for mailbox in self._all_mailboxes():
            if folder_id in mailbox.folders:
                if mailbox.key in self.denied or folder_id in self.hidden_folders:
                    raise _Refused("ErrorFolderNotFound")
                return mailbox, mailbox.folders[folder_id]
        raise _Refused("ErrorFolderNotFound")

    def _resolve_parent(self, node: ET.Element) -> Tuple[Mailbox, str]:
        """(mailbox, folder id) a DistinguishedFolderId / FolderId names."""
        if node.tag == _t("FolderId"):
            mailbox, folder = self._folder(node.get("Id"))
            return mailbox, folder.id
        mailbox = self._mailbox_for(node)
        name = node.get("Id")
        if name == "msgfolderroot":
            if mailbox.key in self.inbox_only:
                raise _Refused("ErrorAccessDenied")
            return mailbox, mailbox.root_id
        if name in _ROLES or name == "calendar":
            if mailbox.key in self.inbox_only and name != "inbox":
                raise _Refused("ErrorFolderNotFound")
            return mailbox, mailbox.by_role(name).id
        raise _Refused("ErrorFolderNotFound")

    # ------------------------------------------------------------ rendering

    @staticmethod
    def _folder_xml(folder: Folder) -> str:
        unread = sum(1 for m in folder.messages if not m.is_read)
        return (
            f'<t:{folder.kind}><t:FolderId Id="{escape(folder.id)}" ChangeKey="AQAAAA=="/>'
            f'<t:ParentFolderId Id="{escape(folder.parent_id or "")}"/>'
            f"<t:FolderClass>{escape(folder.folder_class)}</t:FolderClass>"
            f"<t:DisplayName>{escape(folder.name)}</t:DisplayName>"
            f"<t:TotalCount>{len(folder.messages)}</t:TotalCount>"
            f"<t:ChildFolderCount>0</t:ChildFolderCount>"
            + (f"<t:UnreadCount>{unread}</t:UnreadCount>" if folder.kind == "Folder" else "")
            + f"</t:{folder.kind}>"
        )

    def _item_xml(self, message: Message, folder: Folder, fields: List[str], *, body_type: str = "Text",
                  mime: bool = False) -> str:
        parts = []
        if mime:
            import base64
            parts.append(f'<t:MimeContent CharacterSet="UTF-8">{base64.b64encode(message.mime()).decode()}</t:MimeContent>')
        parts.append(f'<t:ItemId Id="{escape(message.id)}" ChangeKey="CQAAAA=="/>')
        if "item:ParentFolderId" in fields:
            parts.append(f'<t:ParentFolderId Id="{escape(folder.id)}"/>')
        if "item:Subject" in fields:
            parts.append(f"<t:Subject>{escape(message.subject)}</t:Subject>")
        if "item:Body" in fields:
            served = "HTML" if message.html else body_type
            parts.append(f'<t:Body BodyType="{served}">{escape(message.body)}</t:Body>')
        if "item:Attachments" in fields and message.attachments:
            parts.append("<t:Attachments>" + "".join(
                f'<t:FileAttachment><t:AttachmentId Id="att{i}"/><t:Name>{escape(name)}</t:Name></t:FileAttachment>'
                for i, name in enumerate(message.attachments)) + "</t:Attachments>")
        if "item:DateTimeReceived" in fields:
            parts.append(f"<t:DateTimeReceived>{message.received}</t:DateTimeReceived>")
        if "item:Size" in fields:
            parts.append(f"<t:Size>{len(message.body.encode()) + 512}</t:Size>")
        if "item:HasAttachments" in fields:
            parts.append(f"<t:HasAttachments>{str(bool(message.attachments)).lower()}</t:HasAttachments>")
        if "item:Preview" in fields:
            parts.append(f"<t:Preview>{escape(' '.join(message.body.split())[:255])}</t:Preview>")
        if "item:WebClientReadFormQueryString" in fields and self.web_link_base:
            link = f"{self.web_link_base}?ItemID={message.id[:24]}&exvsurl=1&viewmodel=ReadMessageItem"
            parts.append(f"<t:WebClientReadFormQueryString>{escape(link)}</t:WebClientReadFormQueryString>")
        if "message:ToRecipients" in fields and message.to:
            parts.append("<t:ToRecipients>" + "".join(_box(n, a) for n, a in message.to) + "</t:ToRecipients>")
        if "message:CcRecipients" in fields and message.cc:
            parts.append("<t:CcRecipients>" + "".join(_box(n, a) for n, a in message.cc) + "</t:CcRecipients>")
        if "message:From" in fields:
            # Listings carry the display name only; a full read adds the address.
            address = message.sender_email if "item:Body" in fields else None
            parts.append(f"<t:From>{_box(message.sender_name, address)}</t:From>")
        if "message:IsRead" in fields:
            parts.append(f"<t:IsRead>{str(message.is_read).lower()}</t:IsRead>")
        return f"<t:{message.kind}>{''.join(parts)}</t:{message.kind}>"

    # ------------------------------------------------------------ operations

    def handle(self, body: bytes) -> Tuple[int, bytes]:
        """Answer one SOAP request: ``(http status, response body)``."""
        envelope = ET.fromstring(body)
        operation = envelope.find(f"{{{S}}}Body")[0]
        name = operation.tag.rsplit("}", 1)[-1]
        self.operations.append(name)
        self.requests.append(operation)
        if self.busy_requests > 0:
            self.busy_requests -= 1
            return 500, _fault("ErrorServerBusy", back_off_ms=self.busy_back_off_ms)
        if name not in READ_OPERATIONS and name != "GetUserAvailabilityRequest":
            return 500, _fault("ErrorInvalidRequest")
        version = envelope.find(f"{{{S}}}Header/{_t('RequestServerVersion')}")
        if version is None or not version.get("Version"):
            return 500, _fault("ErrorInvalidServerVersion")
        if name == "GetUserAvailabilityRequest":
            self.operations[-1] = "GetUserAvailability"
            return self._GetUserAvailability(operation)
        messages = getattr(self, f"_{name}")(operation)
        return 200, _envelope(name, messages)

    def _fields(self, operation: ET.Element, shape: str) -> List[str]:
        return [f.get("FieldURI") for f in operation.findall(f"{_m(shape)}/{_t('AdditionalProperties')}/{_t('FieldURI')}")]

    def _GetFolder(self, operation: ET.Element) -> List[str]:
        out = []
        for node in operation.find(_m("FolderIds")):
            try:
                mailbox, folder_id = self._resolve_parent(node)
                out.append(_ok("GetFolder", f"<m:Folders>{self._folder_xml(mailbox.folders[folder_id])}</m:Folders>"))
            except _Refused as refusal:
                out.append(_error("GetFolder", refusal.code))
        return out

    def _FindFolder(self, operation: ET.Element) -> List[str]:
        if operation.get("Traversal") != "Deep":
            return [_error("FindFolder", "ErrorInvalidOperation")]
        view = operation.find(_m("IndexedPageFolderView"))
        offset, size = int(view.get("Offset")), min(int(view.get("MaxEntriesReturned")), self.max_page)
        out = []
        for node in operation.find(_m("ParentFolderIds")):
            try:
                mailbox, folder_id = self._resolve_parent(node)
            except _Refused as refusal:
                out.append(_error("FindFolder", refusal.code))
                continue
            everything = mailbox.descendants(folder_id)
            page = everything[offset:offset + size]
            last = offset + len(page) >= len(everything)
            out.append(_ok("FindFolder", (
                f'<m:RootFolder IndexedPagingOffset="{offset + len(page)}" TotalItemsInView="{len(everything)}" '
                f'IncludesLastItemInRange="{str(last).lower()}"><t:Folders>'
                + "".join(self._folder_xml(f) for f in page) + "</t:Folders></m:RootFolder>")))
        return out

    def _FindItem(self, operation: ET.Element) -> List[str]:
        fields = self._fields(operation, "ItemShape")
        if operation.find(_m("CalendarView")) is not None:
            return self._calendar_view(operation, fields)
        if self.reject_listing_extras and {"item:Preview", "item:WebClientReadFormQueryString"} & set(fields):
            return [_error("FindItem", "ErrorInvalidPropertyRequest")]
        view = operation.find(_m("IndexedPageItemView"))
        offset, size = int(view.get("Offset")), min(int(view.get("MaxEntriesReturned")), self.max_page)
        query = operation.findtext(_m("QueryString"))
        restriction = operation.find(_m("Restriction"))
        if query is not None and restriction is not None:
            return [_error("FindItem", "ErrorInvalidOperation")]
        parents = list(operation.find(_m("ParentFolderIds")))
        if query is not None and len(parents) > 1 and self.reject_multi_folder_search:
            return [_error("FindItem", "ErrorInvalidOperation") for _ in parents]
        descending = operation.find(f"{_m('SortOrder')}/{_t('FieldOrder')}")
        out = []
        for node in parents:
            try:
                _, folder_id = self._resolve_parent(node)
                _, folder = self._folder(folder_id)
            except _Refused as refusal:
                out.append(_error("FindItem", refusal.code))
                continue
            rows = [m for m in folder.messages
                    if _matches_restriction(m, restriction) and _matches_query(m, query)]
            if descending is not None:
                rows.sort(key=lambda m: m.received, reverse=descending.get("Order") == "Descending")
            page = rows[offset:offset + size]
            last = offset + len(page) >= len(rows)
            out.append(_ok("FindItem", (
                f'<m:RootFolder IndexedPagingOffset="{offset + len(page)}" TotalItemsInView="{len(rows)}" '
                f'IncludesLastItemInRange="{str(last).lower()}"><t:Items>'
                + "".join(self._item_xml(m, folder, fields) for m in page) + "</t:Items></m:RootFolder>")))
        return out

    def _GetItem(self, operation: ET.Element) -> List[str]:
        fields = self._fields(operation, "ItemShape")
        body_type = operation.findtext(f"{_m('ItemShape')}/{_t('BodyType')}") or "Best"
        out = []
        for node in operation.find(_m("ItemIds")):
            wanted = node.get("Id")
            event = self._find_event(wanted)
            if event is not None:
                if self.reject_listing_extras and {"item:WebClientReadFormQueryString",
                                                   "calendar:JoinOnlineMeetingUrl"} & set(fields):
                    out.append(_error("GetItem", "ErrorInvalidPropertyRequest"))
                else:
                    out.append(_ok("GetItem", f"<m:Items>{self._event_xml(event, fields)}</m:Items>"))
                continue
            hit = None
            for mailbox in self._all_mailboxes():
                if mailbox.key in self.denied:
                    continue
                visible = None
                if mailbox.key in self.inbox_only:
                    # Folder-level sharing: nothing outside the Inbox subtree opens.
                    inbox = mailbox.by_role("inbox").id
                    visible = {inbox, *(f.id for f in mailbox.descendants(inbox))}
                for folder in mailbox.folders.values():
                    if visible is not None and folder.id not in visible:
                        continue
                    for message in folder.messages:
                        if message.id == wanted and folder.id not in self.hidden_folders:
                            hit = (message, folder)
            if hit is None:
                well_formed = bool(re.fullmatch(r"[A-Za-z0-9+/=_-]{8,}", wanted or ""))
                out.append(_error("GetItem", "ErrorItemNotFound" if well_formed else "ErrorInvalidIdMalformed"))
                continue
            want_mime = (operation.findtext(f"{_m('ItemShape')}/{_t('IncludeMimeContent')}") or "").lower() == "true"
            out.append(_ok("GetItem", "<m:Items>"
                           + self._item_xml(hit[0], hit[1], fields, body_type=body_type, mime=want_mime)
                           + "</m:Items>"))
        return out


    # -------------------------------------------------------------- calendar

    def _find_event(self, wanted: str) -> Optional[CalendarEvent]:
        for mailbox in self._all_mailboxes():
            if mailbox.key in self.denied:
                continue
            for event in mailbox.events:
                if event.id == wanted:
                    return event
        return None

    def _event_xml(self, event: CalendarEvent, fields: List[str]) -> str:
        parts = [f'<t:ItemId Id="{escape(event.id)}" ChangeKey="DwAAAA=="/>']
        if "item:Subject" in fields:
            parts.append(f"<t:Subject>{escape(event.subject)}</t:Subject>")
        if "item:Sensitivity" in fields:
            parts.append("<t:Sensitivity>Normal</t:Sensitivity>")
        if "item:Body" in fields:
            parts.append(f'<t:Body BodyType="Text">{escape(event.body)}</t:Body>')
        if "item:Categories" in fields:
            parts.append("<t:Categories/>")
        # Display strings: attendee names only, "; "-separated, as Exchange
        # fills them; a listing may ask for these though not for the lists.
        if "item:DisplayCc" in fields and event.optional:
            parts.append(f"<t:DisplayCc>{escape('; '.join(n for n, _, _ in event.optional))}</t:DisplayCc>")
        if "item:DisplayTo" in fields and event.required:
            parts.append(f"<t:DisplayTo>{escape('; '.join(n for n, _, _ in event.required))}</t:DisplayTo>")
        if "item:WebClientReadFormQueryString" in fields and self.web_link_base:
            link = f"{self.web_link_base}?ItemID={event.id[:24]}&exvsurl=1&viewmodel=CalendarItem"
            parts.append(f"<t:WebClientReadFormQueryString>{escape(link)}</t:WebClientReadFormQueryString>")
        if "calendar:Start" in fields:
            parts.append(f"<t:Start>{event.start}</t:Start>")
        if "calendar:End" in fields:
            parts.append(f"<t:End>{event.end}</t:End>")
        if "calendar:IsAllDayEvent" in fields:
            parts.append(f"<t:IsAllDayEvent>{str(event.all_day).lower()}</t:IsAllDayEvent>")
        if "calendar:LegacyFreeBusyStatus" in fields:
            parts.append(f"<t:LegacyFreeBusyStatus>{event.free_busy}</t:LegacyFreeBusyStatus>")
        if "calendar:Location" in fields and event.location:
            parts.append(f"<t:Location>{escape(event.location)}</t:Location>")
        if "calendar:IsMeeting" in fields:
            parts.append(f"<t:IsMeeting>{str(bool(event.required or event.optional)).lower()}</t:IsMeeting>")
        if "calendar:IsCancelled" in fields:
            parts.append(f"<t:IsCancelled>{str(event.cancelled).lower()}</t:IsCancelled>")
        if "calendar:IsRecurring" in fields:
            parts.append(f"<t:IsRecurring>{str(event.item_type != 'Single').lower()}</t:IsRecurring>")
        if "calendar:CalendarItemType" in fields:
            parts.append(f"<t:CalendarItemType>{event.item_type}</t:CalendarItemType>")
        if "calendar:MyResponseType" in fields:
            parts.append(f"<t:MyResponseType>{event.my_response}</t:MyResponseType>")
        if "calendar:Organizer" in fields:
            # Listings carry the name only, like a message's From.
            address = event.organizer[1] if "item:Body" in fields else None
            parts.append(f"<t:Organizer>{_box(event.organizer[0], address)}</t:Organizer>")
        for tag, people in (("RequiredAttendees", event.required), ("OptionalAttendees", event.optional)):
            if f"calendar:{tag}" in fields and people:
                parts.append(f"<t:{tag}>" + "".join(
                    f"<t:Attendee>{_box(n, a)}<t:ResponseType>{r}</t:ResponseType></t:Attendee>"
                    for n, a, r in people) + f"</t:{tag}>")
        if "calendar:JoinOnlineMeetingUrl" in fields and event.online_url:
            parts.append(f"<t:JoinOnlineMeetingUrl>{escape(event.online_url)}</t:JoinOnlineMeetingUrl>")
        return f"<t:CalendarItem>{''.join(parts)}</t:CalendarItem>"

    def _calendar_view(self, operation: ET.Element, fields: List[str]) -> List[str]:
        not_in_find = {"item:Body", "calendar:RequiredAttendees", "calendar:OptionalAttendees", "calendar:Resources"}
        if not_in_find & set(fields):
            return [_error("FindItem", "ErrorInvalidPropertyRequest")]
        if self.reject_listing_extras and {"item:WebClientReadFormQueryString"} & set(fields):
            return [_error("FindItem", "ErrorInvalidPropertyRequest")]
        if any(operation.find(_m(tag)) is not None for tag in ("Restriction", "SortOrder", "QueryString")):
            return [_error("FindItem", "ErrorInvalidOperation")]
        view = operation.find(_m("CalendarView"))
        start, end = view.get("StartDate"), view.get("EndDate")
        size = int(view.get("MaxEntriesReturned") or 1000)
        out = []
        for node in operation.find(_m("ParentFolderIds")):
            try:
                mailbox, folder_id = self._resolve_parent(node)
                _, folder = self._folder(folder_id)
            except _Refused as refusal:
                out.append(_error("FindItem", refusal.code))
                continue
            if folder.kind != "CalendarFolder":
                out.append(_error("FindItem", "ErrorInvalidOperation"))
                continue
            rows = sorted((e for e in mailbox.events if e.start < end and e.end > start),
                          key=lambda e: (e.start, e.id))
            page = rows[:size]
            last = len(page) >= len(rows)
            out.append(_ok("FindItem", (
                f'<m:RootFolder TotalItemsInView="{len(page)}" IncludesLastItemInRange="{str(last).lower()}">'
                "<t:Items>" + "".join(self._event_xml(e, fields) for e in page) + "</t:Items></m:RootFolder>")))
        return out

    def _busy_of(self, address: str, start: str, end: str):
        key = address.lower()
        if key in self.no_free_busy_access:
            raise _Refused("ErrorNoFreeBusyAccess")
        if key in self.shared:
            return [(e.start, e.end, e.free_busy) for e in self.shared[key].events
                    if not e.cancelled and e.start < end and e.end > start]
        if key in self.directory:
            return [(s, e, b) for s, e, b in self.directory[key] if s < end and e > start]
        raise _Refused("ErrorMailRecipientNotFound")

    def _GetUserAvailability(self, operation: ET.Element) -> Tuple[int, bytes]:
        zone = operation.find(_t("TimeZone"))
        if zone is None or (zone.findtext(_t("Bias")) or "").strip() != "0":
            # This fake answers in UTC only; any other zone would shift every time.
            return 500, _fault("ErrorInvalidRequest")
        window = operation.find(f"{_t('FreeBusyViewOptions')}/{_t('TimeWindow')}")
        start = window.findtext(_t("StartTime")) + "Z"
        end = window.findtext(_t("EndTime")) + "Z"
        responses = []
        for data in operation.find(_m("MailboxDataArray")):
            address = data.findtext(f"{_t('Email')}/{_t('Address')}") or ""
            try:
                busy = self._busy_of(address, start, end)
            except _Refused as refusal:
                responses.append(
                    '<FreeBusyResponse><ResponseMessage ResponseClass="Error">'
                    f"<MessageText>The request failed.</MessageText><ResponseCode>{refusal.code}</ResponseCode>"
                    "</ResponseMessage><FreeBusyView><FreeBusyViewType>None</FreeBusyViewType></FreeBusyView>"
                    "</FreeBusyResponse>")
                continue
            events = "".join(
                f"<CalendarEvent><StartTime>{s[:-1]}</StartTime><EndTime>{e[:-1]}</EndTime>"
                f"<BusyType>{b}</BusyType></CalendarEvent>" for s, e, b in sorted(busy))
            responses.append(
                '<FreeBusyResponse><ResponseMessage ResponseClass="Success"><ResponseCode>NoError</ResponseCode>'
                "</ResponseMessage><FreeBusyView><FreeBusyViewType xmlns=\"" + T + "\">FreeBusy</FreeBusyViewType>"
                f'<CalendarEventArray xmlns="{T}">{events}</CalendarEventArray></FreeBusyView></FreeBusyResponse>')
        body = (
            f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{S}"><s:Body>'
            f'<GetUserAvailabilityResponse xmlns="{M}"><FreeBusyResponseArray>'
            + "".join(responses) + "</FreeBusyResponseArray></GetUserAvailabilityResponse></s:Body></s:Envelope>"
        ).encode()
        return 200, body


class _Refused(Exception):
    def __init__(self, code: str):
        self.code = code


def _box(name: Optional[str], address: Optional[str]) -> str:
    inner = f"<t:Name>{escape(name)}</t:Name>" if name else ""
    if address:
        inner += f"<t:EmailAddress>{escape(address)}</t:EmailAddress><t:RoutingType>SMTP</t:RoutingType>"
    return f"<t:Mailbox>{inner}</t:Mailbox>"


def _ok(operation: str, inner: str) -> str:
    return (f'<m:{operation}ResponseMessage ResponseClass="Success">'
            f"<m:ResponseCode>NoError</m:ResponseCode>{inner}</m:{operation}ResponseMessage>")


def _error(operation: str, code: str) -> str:
    return (f'<m:{operation}ResponseMessage ResponseClass="Error">'
            f"<m:MessageText>The request failed.</m:MessageText><m:ResponseCode>{code}</m:ResponseCode>"
            f"<m:DescriptiveLinkKey>0</m:DescriptiveLinkKey></m:{operation}ResponseMessage>")


def _envelope(operation: str, messages: List[str]) -> bytes:
    return (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{S}"><s:Header>'
        f'<h:ServerVersionInfo xmlns:h="{T}" MajorVersion="15" MinorVersion="2" Version="V2017_07_11"/></s:Header>'
        f'<s:Body><m:{operation}Response xmlns:m="{M}" xmlns:t="{T}"><m:ResponseMessages>'
        + "".join(messages) + f"</m:ResponseMessages></m:{operation}Response></s:Body></s:Envelope>"
    ).encode()


def _fault(code: str, *, back_off_ms: Optional[int] = None) -> bytes:
    extra = ""
    if back_off_ms is not None:
        extra = (f'<t:MessageXml xmlns:t="{T}"><t:Value Name="BackOffMilliseconds">{back_off_ms}</t:Value>'
                 "</t:MessageXml>")
    return (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{S}"><s:Body><s:Fault>'
        "<faultcode>s:Server</faultcode><faultstring>The request failed.</faultstring><detail>"
        f'<e:ResponseCode xmlns:e="{E}">{code}</e:ResponseCode>{extra}</detail></s:Fault></s:Body></s:Envelope>'
    ).encode()


def _matches_restriction(message: Message, restriction: Optional[ET.Element]) -> bool:
    if restriction is None:
        return True
    holder = restriction[0]
    conditions = list(holder) if holder.tag == _t("And") else [holder]
    for condition in conditions:
        field_uri = condition.find(_t("FieldURI")).get("FieldURI")
        value = condition.find(f"{_t('FieldURIOrConstant')}/{_t('Constant')}").get("Value")
        actual = {"message:IsRead": str(message.is_read).lower(), "item:DateTimeReceived": message.received}[field_uri]
        operator = condition.tag.rsplit("}", 1)[-1]
        if operator == "IsEqualTo" and actual != value:
            return False
        if operator == "IsGreaterThanOrEqualTo" and not actual >= value:
            return False
        if operator == "IsLessThan" and not actual < value:
            return False
        if operator == "IsLessThanOrEqualTo" and not actual <= value:
            return False
        if operator not in ("IsEqualTo", "IsGreaterThanOrEqualTo", "IsLessThan", "IsLessThanOrEqualTo"):
            raise AssertionError(f"unexpected restriction {operator}")
    return True


_TERM = re.compile(r'(?:(from|subject):)?(?:"([^"]*)"|(\S+))', re.IGNORECASE)


def _matches_query(message: Message, query: Optional[str]) -> bool:
    """A small keyword search: terms are ANDed unless joined by OR;
    ``from:`` and ``subject:`` scope a term; quotes make a phrase."""
    if query is None:
        return True

    def term_hits(scope: Optional[str], text: str) -> bool:
        text = text.lower()
        sender = f"{message.sender_name} {message.sender_email}".lower()
        if scope and scope.lower() == "from":
            return text in sender
        if scope and scope.lower() == "subject":
            return text in message.subject.lower()
        return text in f"{message.subject} {message.body} {sender}".lower()

    alternatives = re.split(r"\s+OR\s+", query.strip())
    for alternative in alternatives:
        terms = [(m.group(1), m.group(2) if m.group(2) is not None else m.group(3))
                 for m in _TERM.finditer(alternative)]
        if terms and all(term_hits(scope, text) for scope, text in terms):
            return True
    return False
