"""Dashboard schema-change emails: an org setting, off by default.

The inbox notification always goes. Only when an admin turns the setting on
does each person notified also get an email, listing just the dashboards they
may see. Only who may manage settings reads or changes it.
"""
import asyncio

import pytest

from tests.e2e.dashboards.dashboard_setup import as_
from tests.e2e.dashboards.test_dashboard_dependencies import _diff, _schema_change
from tests.e2e.dashboards.test_dashboard_usage import _dashboard_reading, _publish, spawned  # noqa: F401

PATH = "/api/organization/dashboard-schema-alerts"


@pytest.fixture
def sent(monkeypatch):
    """The emails the sender was asked for: (recipients, agent, dashboards)."""
    from app.services.notification_service import notification_service

    calls = []

    async def capture(recipient_emails, *, agent_name, dashboards, base_url, organization_id=None, locale=None):
        calls.append((list(recipient_emails), agent_name, dashboards))
        return True

    monkeypatch.setattr(notification_service, "send_dashboard_schema_change", capture)
    return calls


@pytest.mark.e2e
def test_the_setting_is_off_until_an_admin_turns_it_on(corpus, test_client):
    admin = as_(corpus, "admin")
    assert test_client.get(PATH, headers=admin).json() == {"email_enabled": False}
    assert test_client.put(PATH, headers=admin, json={"email_enabled": True}).json() == {"email_enabled": True}
    assert test_client.get(PATH, headers=admin).json() == {"email_enabled": True}


@pytest.mark.e2e
def test_only_who_may_manage_settings_reads_or_changes_it(corpus, test_client):
    member = as_(corpus, "member")
    assert test_client.get(PATH, headers=member).status_code == 403
    assert test_client.put(PATH, headers=member, json={"email_enabled": True}).status_code == 403


@pytest.mark.e2e
def test_no_email_while_the_setting_is_off(corpus, corpus_rows, test_client, spawned, sent):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)

    affected, _ = _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))

    assert [d["id"] for d in affected] == [aid]  # the inbox was told...
    while spawned:
        asyncio.run(spawned.pop(0))
    assert sent == []  # ...nobody was emailed


@pytest.mark.e2e
def test_once_on_each_person_notified_is_emailed_what_they_may_see(corpus, corpus_rows, test_client, spawned, sent):
    assert test_client.put(PATH, headers=as_(corpus, "admin"), json={"email_enabled": True}).status_code == 200
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)

    _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))
    assert sent == []  # not sent inline: the schema refresh does not wait for SMTP
    while spawned:
        asyncio.run(spawned.pop(0))

    by_recipient = {tuple(r): dashboards for r, _, dashboards in sent}
    people = corpus.cast.people
    # The owner and the org admin (a manager of the agent) were notified: both emailed.
    assert (people["owner"].email,) in by_recipient and (people["admin"].email,) in by_recipient
    for dashboards in by_recipient.values():
        assert [d["id"] for d in dashboards] == [aid]
        assert dashboards[0]["problems"][0]["column"] == cols[0]
    assert by_recipient[(people["owner"].email,)][0]["can_fix"] is True
    assert by_recipient[(people["admin"].email,)][0]["can_fix"] is False
    assert len(sent) == len(by_recipient)  # one email per person


def test_the_email_lists_each_dashboard_and_what_broke():
    from app.services.email_renderer import render_dashboard_schema_email

    dashboards = [
        {"title": "<b>Sales</b>", "link": "/d/1", "status": "will_fail",
         "problems": [{"kind": "column_removed", "table": "orders", "column": "amount", "query": "q"}]},
        {"title": "Orders", "link": "/d/2", "status": "changed",
         "problems": [{"kind": "result_changed", "query": "q", "issues": [],
                       "retyped": [{"table": "orders", "column": "amount", "from": "REAL", "to": "TEXT"}]}]},
    ]
    subject, html = render_dashboard_schema_email("en", agent_name="Sales agent", dashboards=dashboards,
                                                  base_url="https://bow.example.com/")
    assert subject == "Schema change in Sales agent: dashboards affected"
    assert "&lt;b&gt;Sales&lt;/b&gt;" in html and "<b>Sales</b>" not in html  # names are escaped
    assert 'href="https://bow.example.com/d/1"' in html and 'href="https://bow.example.com/d/2"' in html
    assert "Column amount in orders was removed" in html
    assert "changed type (REAL to TEXT)" in html
    assert "Its next refresh will fail" in html and "Its result changed" in html

    # A column several queries read is one line, not one per query.
    twice = [{**dashboards[0], "problems": [dict(dashboards[0]["problems"][0], query=q) for q in ("q1", "q2", "q3")]}]
    _, grouped = render_dashboard_schema_email("en", agent_name="A", dashboards=twice, base_url="https://x")
    assert grouped.count("Column amount in orders was removed") == 1

    _, rtl = render_dashboard_schema_email("he", agent_name="סוכן", dashboards=dashboards[:1], base_url="https://x")
    assert 'dir="rtl"' in rtl and "העמודה amount בטבלה orders הוסרה" in rtl
