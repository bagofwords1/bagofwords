"""POST /instructions/parse-markdown: a Markdown file read as an instruction
draft. The contract: it stores nothing, keeps every word of the file, honours
the metadata our own exports write, and is open to whoever may author an
instruction somewhere — an agent, a folder or the whole organization."""

import io
import zipfile

import pytest

from tests.fixtures.http import auth_headers

PARSE = "/api/instructions/parse-markdown"


@pytest.fixture
def parse(test_client, bootstrap_admin):
    admin = bootstrap_admin("admin")
    headers = auth_headers(admin["token"], admin["org_id"])

    def _parse(content, name="notes.md", headers=headers):
        data = content.encode() if isinstance(content, str) else content
        return test_client.post(PARSE, files={"file": (name, data, "text/markdown")}, headers=headers)

    _parse.admin, _parse.headers = admin, headers
    return _parse


@pytest.mark.parametrize("content,title,text", [
    # A leading heading becomes the title and leaves the body.
    ("# Refund rules\r\n\r\nNet of tax.\r\n", "Refund rules", "Net of tax."),
    ("\ufeff# הנחיה — מכירות #\n\nגוף", "הנחיה — מכירות", "גוף"),
    # A later one names the document but stays in place.
    ("Intro\n\n# Margin\n\nBody", "Margin", "Intro\n\n# Margin\n\nBody"),
    # A comment in a code block is not a heading.
    ("```sh\n# install\n```\nBody", "notes", "```sh\n# install\n```\nBody"),
    ("## Only a subheading", "notes", "## Only a subheading"),
    # Frontmatter wins over the heading, which then stays in the text.
    ("---\ntitle: Meta\n---\n# Heading\nBody", "Meta", "# Heading\nBody"),
    # Rules and broken YAML that merely look like frontmatter are content.
    ("---\nJust prose\n---\nBody", "notes", "---\nJust prose\n---\nBody"),
    ("---\na: b: c\n---\nBody", "notes", "---\na: b: c\n---\nBody"),
])
def test_title_and_text(parse, content, title, text):
    response = parse(content)
    assert response.status_code == 200, response.text
    assert (response.json()["title"], response.json()["text"]) == (title, text)


@pytest.mark.parametrize("frontmatter,expected", [
    ("", {"load_mode": "intelligent", "status": "published", "category": "general", "kind": "instruction"}),
    ("title: t\nload_mode: always\nstatus: draft\ncategory: dashboard",
     {"load_mode": "always", "status": "draft", "category": "dashboard"}),
    ("alwaysApply: true", {"load_mode": "always"}),
    ("alwaysApply: false", {"load_mode": "intelligent"}),
    ("name: churn\ndescription: When asked about churn\nkind: skill",
     {"title": "churn", "description": "When asked about churn", "kind": "skill"}),
    # Values this app doesn't know fall back instead of failing the import.
    ("load_mode: [x]\nstatus: archived\ncategory: {a: 1}\nkind: 3\ntitle: 2024",
     {"title": "2024", "load_mode": "intelligent", "status": "published", "category": "general",
      "kind": "instruction"}),
])
def test_metadata(parse, frontmatter, expected):
    response = parse(f"---\n{frontmatter}\n---\nBody" if frontmatter else "Body")
    assert response.status_code == 200, response.text
    assert response.json().items() >= expected.items()


@pytest.mark.parametrize("content,name,code", [
    (b"text", "notes.docx", "instruction_import.invalid_file"),
    (b"\x89PNG\x00\xff", "image.md", "instruction_import.invalid_file"),
    (b"a\x00b", "nul.md", "instruction_import.invalid_file"),
    (b"  \n", "blank.md", "instruction_import.empty"),
    (b"---\ntitle: x\n---\n", "meta-only.md", "instruction_import.empty"),
    (b"a" * (1024 * 1024 + 1), "big.md", "instruction_import.too_large"),
# Named, or pytest puts the whole 1 MB file in the test id and CI's log stalls on it.
], ids=["docx", "binary", "nul", "blank", "meta-only", "too-large"])
def test_rejected_files(parse, content, name, code):
    response = parse(content, name)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == code


def test_exported_instruction_reads_back(parse, test_client, sqlite_data_source):
    """What "Export agent" writes for an instruction imports as the same one,
    and reading it does not create anything."""
    org = parse.admin["org_id"]
    agent = sqlite_data_source(name="sales", user_token=parse.admin["token"], org_id=org)
    original = {"title": "Net revenue: rules", "text": "Subtract refunds.\n\n| a | b |\n|---|---|\n| 1 | 2 |",
                "load_mode": "always", "status": "published", "category": "code_gen"}
    created = test_client.post("/api/instructions", headers=parse.headers,
                               json={**original, "data_source_ids": [agent["id"]]})
    assert created.status_code == 200, created.text

    def listed():
        rows = test_client.get("/api/instructions", headers=parse.headers).json()
        return {row["id"] for row in rows.get("items", rows)}

    before = listed()
    assert created.json()["id"] in before
    bundle = test_client.get(f"/api/data_sources/{agent['id']}/instructions/export", headers=parse.headers)
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as zf:
        files = [n for n in zf.namelist() if n.startswith("instructions/")]
        drafts = [parse(zf.read(n), n).json() for n in files]
    assert any(draft.items() >= original.items() for draft in drafts), drafts
    assert listed() == before


def test_who_may_parse(parse, test_client, invite_user_to_org):
    """A folder author passes with no agent or org-level grant; a member who
    can author nowhere does not."""
    org = parse.admin["org_id"]
    author, member = (invite_user_to_org(org_id=org, admin_token=parse.admin["token"]) for _ in range(2))
    folder = test_client.post("/api/folders", headers=parse.headers, json={"name": "Finance"}).json()["id"]
    shared = test_client.put(f"/api/folders/{folder}/share", headers=parse.headers,
                             json={"principal_type": "user", "principal_id": author["user_id"], "role": "Manager"})
    assert shared.status_code == 200, shared.text

    author_headers = auth_headers(author["token"], org)
    draft = parse("# Accruals\n\nUse month end.", headers=author_headers)
    assert draft.status_code == 200, draft.text
    saved = test_client.post("/api/instructions", headers=author_headers,
                             json={**draft.json(), "folder_ids": [folder], "owner_folder_id": folder})
    assert saved.status_code == 200, saved.text
    assert [f["id"] for f in saved.json()["folders"]] == [folder]

    assert parse("# x\n\ny", headers=auth_headers(member["token"], org)).status_code == 403
