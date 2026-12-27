"""The shipped pre-built skill library must be well-formed.

`_parse_skill_file` drops a malformed file with a log line rather than raising,
so a typo in frontmatter would silently remove a skill from the catalog. These
tests are what turns that into a failing build.
"""


from app.ai.skills.catalog import (
    LIBRARY_DIR,
    MAX_DESCRIPTION_LEN,
    _parse_skill_file,
    get_prebuilt_skill,
    list_default_skills,
    list_prebuilt_skills,
)

#: The curated opening of the catalog, in the order an admin sees it. These
#: are also the entries every new organization starts with. Anything else is
#: listed after them, alphabetically, and stays off until enabled.
CURATED_ORDER = [
    "train-agent",
    # Training against a user-given target, over every item.
    "learning-loop",
    # Installed everywhere, advertised only while model_training is on.
    "prepare-training-data",
    "audit-instructions",
    # Task-based app design is the default; dashboards remain a supported view.
    "data-app-design",
    "create-chatbot",
    "complex-dashboard",
    "migrate-bi-dashboard",
    "usage-review",
    "erd-mermaid",
    "create-evals",
    # Installed everywhere, advertised only while enable_demo_data_generation is on.
    "demo-data",
    # Installed everywhere, advertised only while enable_sandbox_browser is on.
    "scrape-with-code",
]


def _library_files():
    return sorted(LIBRARY_DIR.glob("*.md"))


def test_catalog_exposes_every_file():
    assert len(list_prebuilt_skills()) == len(_library_files())


def test_curated_entries_are_enabled_by_default_and_nothing_else_is():
    assert [s.key for s in list_default_skills()] == CURATED_ORDER
    off = {s.key for s in list_prebuilt_skills()} - set(CURATED_ORDER)
    assert all(get_prebuilt_skill(k).default_enabled is False for k in off)


def test_malformed_files_are_rejected(tmp_path):
    """Guards the parser itself — each of these must be dropped, not accepted."""
    cases = {
        "no_frontmatter.md": "Just a body with no header",
        "unterminated.md": "---\nkey: unterminated\ntitle: T\n",
        "bad_category.md": (
            "---\nkey: bad_category\ntitle: T\ndescription: Use when testing\n"
            "category: nonsense\nversion: '1.0'\n---\nbody\n"
        ),
        "bad_mode.md": (
            "---\nkey: bad_mode\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\nmodes: [nonsense]\n---\nbody\n"
        ),
        "missing_field.md": (
            "---\nkey: missing_field\ntitle: T\ncategory: general\nversion: '1.0'\n---\nbody\n"
        ),
        "key_mismatch.md": (
            "---\nkey: something_else\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\n---\nbody\n"
        ),
        "empty_body.md": (
            "---\nkey: empty_body\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\n---\n\n"
        ),
        "long_description.md": (
            "---\nkey: long_description\ntitle: T\ndescription: "
            + "x" * (MAX_DESCRIPTION_LEN + 1)
            + "\ncategory: general\nversion: '1.0'\n---\nbody\n"
        ),
        "bad_order.md": (
            "---\nkey: bad_order\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\norder: first\n---\nbody\n"
        ),
        # bool is an int subclass — `order: true` must not parse as order 1.
        "bool_order.md": (
            "---\nkey: bool_order\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\norder: true\n---\nbody\n"
        ),
        "bad_default.md": (
            "---\nkey: bad_default\ntitle: T\ndescription: Use when testing\n"
            "category: general\nversion: '1.0'\ndefault_enabled: yes please\n---\nbody\n"
        ),
    }
    for name, content in cases.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        assert _parse_skill_file(path) is None, f"{name} should have been rejected"


def test_order_and_default_enabled_are_parsed(tmp_path):
    path = tmp_path / "curated.md"
    path.write_text(
        "---\nkey: curated\ntitle: C\ndescription: Use when testing.\n"
        "category: general\nversion: '1.0'\norder: 5\ndefault_enabled: true\n"
        "---\nThe body.\n",
        encoding="utf-8",
    )
    skill = _parse_skill_file(path)
    assert skill is not None
    assert skill.order == 5
    assert skill.default_enabled is True
    assert skill.to_dict()["order"] == 5
    assert skill.to_dict()["default_enabled"] is True
