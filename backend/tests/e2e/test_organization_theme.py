"""E2E: organization branding (Settings → Branding).

The contract: an organization that sets nothing gets the stock theme; what an
admin saves comes back as saved; anything that would make the workspace
unreadable is refused with an error code the UI can localize; every member can
read the theme and only ``manage_settings`` can change it; and one
organization's branding never shows up in another.
"""
import uuid
from io import BytesIO

import pytest
from PIL import Image

THEME = "/api/organization/theme"
BACKGROUND = "/api/organization/theme/background"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


def _image(fmt="PNG", size=(640, 360), color=(12, 20, 40)):
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def org(test_client, create_user, login_user, whoami):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    org = {"id": org_id, "admin": _h(token, org_id)}
    yield org
    # Pictures are files under uploads/branding, outside the per-test database:
    # resetting the theme is what removes them.
    test_client.delete(THEME, headers=org["admin"])


@pytest.fixture
def member(test_client, org, create_user, login_user):
    email = f"mem_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(
        f"/api/organizations/{org['id']}/members",
        json={"organization_id": org["id"], "email": email, "role": "member"},
        headers=org["admin"],
    )
    assert r.status_code == 200, r.text
    create_user(email=email, password="test123")
    return _h(login_user(email, "test123"), org["id"])


@pytest.mark.e2e
def test_an_organization_that_set_nothing_has_no_branding(test_client, org):
    r = test_client.get(THEME, headers=org["admin"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["customized"] is False
    theme = body["theme"]
    assert theme["mode"] == "system"
    assert theme["accent"] is None and theme["background"] is None
    assert theme["font"] is None and theme["heading_font"] is None
    assert theme["home"]["background_url"] is None
    assert theme["home"]["greeting"] == {} and theme["home"]["footer"] == {}
    # The name beside the logo is on unless an admin turns it off.
    assert theme["show_org_name"] is True
    # And dashboards are left alone unless an admin asks.
    assert theme["apply_to_artifacts"] is False
    # The fonts the page offers come from the server, so the two cannot drift.
    assert len(body["fonts"]) > 0


@pytest.mark.e2e
def test_a_saved_theme_reads_back_as_saved(test_client, org):
    fonts = test_client.get(THEME, headers=org["admin"]).json()["fonts"]
    payload = {
        "mode": "dark",
        "accent": "#C9A46B",
        "background": "#0B0B0D",
        "font": fonts[0],
        "heading_font": fonts[-1],
        "radius": "round",
        "tagline": "  Goji ·  AI   Technology ",
        "show_org_name": False,
        "apply_to_artifacts": True,
        "home": {
            "background_focus": "right",
            "background_mirror_rtl": True,
            "greeting": {"en": "Good morning, {name}", "he": "בוקר טוב, {name}"},
            "subtitle": {"he": "במה אפשר לעזור היום?"},
            "footer": {"en": "  Internal   knowledge portal ", "es": "   "},
        },
    }
    r = test_client.put(THEME, json=payload, headers=org["admin"])
    assert r.status_code == 200, r.text
    saved = test_client.get(THEME, headers=org["admin"]).json()
    assert saved["customized"] is True
    theme = saved["theme"]
    assert theme["mode"] == "dark" and theme["radius"] == "round"
    # Colours are normalized to one spelling so the client can compare them.
    assert theme["accent"] == "#c9a46b" and theme["background"] == "#0b0b0d"
    assert theme["font"] == fonts[0] and theme["heading_font"] == fonts[-1]
    # Text is stored as one clean line.
    assert theme["tagline"] == "Goji · AI Technology"
    assert theme["show_org_name"] is False
    assert theme["apply_to_artifacts"] is True
    assert theme["home"]["background_focus"] == "right"
    assert theme["home"]["background_mirror_rtl"] is True
    assert theme["home"]["greeting"] == {"en": "Good morning, {name}", "he": "בוקר טוב, {name}"}
    assert theme["home"]["subtitle"] == {"he": "במה אפשר לעזור היום?"}
    # Text is cleaned per language, and a language left blank is not stored.
    assert theme["home"]["footer"] == {"en": "Internal knowledge portal"}


@pytest.mark.e2e
def test_saving_the_defaults_clears_the_branding(test_client, org):
    assert test_client.put(THEME, json={"mode": "dark", "accent": "#aa3355"}, headers=org["admin"]).status_code == 200
    assert test_client.get(THEME, headers=org["admin"]).json()["customized"] is True
    r = test_client.put(THEME, json={}, headers=org["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["customized"] is False
    assert test_client.get(THEME, headers=org["admin"]).json()["theme"]["accent"] is None


@pytest.mark.e2e
def test_hiding_the_name_beside_the_logo_is_branding_on_its_own(test_client, org):
    r = test_client.put(THEME, json={"show_org_name": False}, headers=org["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["customized"] is True
    assert test_client.get(THEME, headers=org["admin"]).json()["theme"]["show_org_name"] is False
    # Leaving the field out of a later save puts the name back.
    r = test_client.put(THEME, json={"accent": "#224466"}, headers=org["admin"])
    assert r.json()["theme"]["show_org_name"] is True


@pytest.mark.e2e
@pytest.mark.parametrize("field", ["accent", "background"])
@pytest.mark.parametrize("value", ["red", "#12", "#gggggg", "rgb(1,2,3)", "#1234567", "url(x)"])
def test_a_colour_that_is_not_hex_is_refused(test_client, org, field, value):
    r = test_client.put(THEME, json={"mode": "dark", field: value}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "theme.color_invalid"
    assert test_client.get(THEME, headers=org["admin"]).json()["customized"] is False


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["system", "light"])
def test_a_custom_background_needs_the_dark_appearance(test_client, org, mode):
    r = test_client.put(THEME, json={"mode": mode, "background": "#0b0b0d"}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "theme.background_needs_dark"


@pytest.mark.e2e
@pytest.mark.parametrize("background", ["#ffffff", "#f5e9d0", "#808080", "#3a4a6a"])
def test_a_background_too_light_for_readable_text_is_refused(test_client, org, background):
    r = test_client.put(THEME, json={"mode": "dark", "background": background}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "theme.background_too_light"


@pytest.mark.e2e
@pytest.mark.parametrize("background", ["#000000", "#0b0b0d", "#111827", "#1a0f14", "#10201a"])
def test_dark_backgrounds_are_accepted(test_client, org, background):
    r = test_client.put(THEME, json={"mode": "dark", "background": background}, headers=org["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["theme"]["background"] == background


@pytest.mark.e2e
@pytest.mark.parametrize("payload", [
    {"font": "comic-sans"},
    {"heading_font": "../../etc/passwd"},
    {"mode": "midnight"},
    {"radius": "huge"},
    {"tagline": "x" * 200},
    {"home": {"greeting": {"xx": "hello"}}},
    {"home": {"greeting": {"en": "x" * 500}}},
    {"home": {"footer": {"en": "x" * 500}}},
    {"home": {"subtitle": {"zz": "hello"}}},
    {"home": {"background_focus": "top"}},
    {"show_org_name": "sometimes"},
])
def test_values_the_page_cannot_produce_are_refused(test_client, org, payload):
    r = test_client.put(THEME, json=payload, headers=org["admin"])
    assert r.status_code in (400, 422), r.text
    assert test_client.get(THEME, headers=org["admin"]).json()["customized"] is False


@pytest.mark.e2e
def test_text_cannot_carry_control_or_bidi_override_characters(test_client, org):
    r = test_client.put(THEME, json={"tagline": "Goji\u202e evil\u0000\n next"}, headers=org["admin"])
    assert r.status_code == 200, r.text
    tagline = r.json()["theme"]["tagline"]
    assert "\u202e" not in tagline and "\u0000" not in tagline and "\n" not in tagline
    assert tagline.startswith("Goji") and tagline.endswith("next")


@pytest.mark.e2e
def test_every_member_reads_the_theme_and_only_admins_change_it(test_client, org, member):
    assert test_client.put(THEME, json={"accent": "#c9a46b"}, headers=org["admin"]).status_code == 200

    seen = test_client.get(THEME, headers=member)
    assert seen.status_code == 200, seen.text
    assert seen.json()["theme"]["accent"] == "#c9a46b"

    assert test_client.put(THEME, json={"accent": "#000000"}, headers=member).status_code == 403
    assert test_client.delete(THEME, headers=member).status_code == 403
    assert test_client.post(BACKGROUND, files={"image": ("bg.png", _image(), "image/png")}, headers=member).status_code == 403
    assert test_client.delete(BACKGROUND, headers=member).status_code == 403
    assert test_client.get(THEME, headers=org["admin"]).json()["theme"]["accent"] == "#c9a46b"


@pytest.mark.e2e
def test_the_generic_settings_writer_cannot_set_the_theme(test_client, org):
    """The theme is validated by its own endpoint; the generic writer must not
    be a way around that."""
    r = test_client.put(
        "/api/organization/settings",
        json={"config": {"theme": {"mode": "dark", "background": "#ffffff"}}},
        headers=org["admin"],
    )
    assert r.status_code == 403, r.text
    assert test_client.get(THEME, headers=org["admin"]).json()["customized"] is False


@pytest.mark.e2e
def test_other_settings_survive_a_theme_change(test_client, org):
    r = test_client.put("/api/organization/locale", json={"locale": "he"}, headers=org["admin"])
    assert r.status_code == 200, r.text
    assert test_client.put(THEME, json={"mode": "dark", "accent": "#c9a46b"}, headers=org["admin"]).status_code == 200
    assert test_client.delete(THEME, headers=org["admin"]).status_code == 200
    assert test_client.get("/api/organization/locale", headers=org["admin"]).json()["org_locale"] == "he"


@pytest.mark.e2e
@pytest.mark.parametrize("fmt,content_type", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_a_background_picture_is_stored_and_served(test_client, org, fmt, content_type):
    r = test_client.post(BACKGROUND, files={"image": (f"bg.{fmt.lower()}", _image(fmt), content_type)}, headers=org["admin"])
    assert r.status_code == 200, r.text
    url = r.json()["theme"]["home"]["background_url"]
    assert url and r.json()["customized"] is True

    # Drawn as a CSS background, so it must load without credentials.
    served = test_client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/jpeg"
    picture = Image.open(BytesIO(served.content))
    assert picture.format == "JPEG" and picture.size == (640, 360)


@pytest.mark.e2e
def test_a_large_picture_is_scaled_down(test_client, org):
    r = test_client.post(BACKGROUND, files={"image": ("bg.png", _image(size=(5200, 2600)), "image/png")}, headers=org["admin"])
    assert r.status_code == 200, r.text
    served = test_client.get(r.json()["theme"]["home"]["background_url"])
    width, height = Image.open(BytesIO(served.content)).size
    assert width <= 2560 and height <= 1600
    assert abs(width / height - 2.0) < 0.01  # proportions kept


@pytest.mark.e2e
def test_saving_the_theme_keeps_the_picture_and_removing_it_keeps_the_theme(test_client, org):
    up = test_client.post(BACKGROUND, files={"image": ("bg.png", _image(), "image/png")}, headers=org["admin"])
    url = up.json()["theme"]["home"]["background_url"]

    saved = test_client.put(THEME, json={"mode": "dark", "accent": "#c9a46b", "home": {"background_focus": "left"}}, headers=org["admin"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["theme"]["home"]["background_url"] == url
    # A client cannot point the picture somewhere else through the theme.
    forged = test_client.put(
        THEME,
        json={"mode": "dark", "accent": "#c9a46b", "home": {"background_url": "https://evil.example/x.jpg", "background_key": "x.jpg"}},
        headers=org["admin"],
    )
    assert forged.status_code == 200, forged.text
    assert forged.json()["theme"]["home"]["background_url"] == url

    removed = test_client.delete(BACKGROUND, headers=org["admin"])
    assert removed.status_code == 200, removed.text
    assert removed.json()["theme"]["home"]["background_url"] is None
    assert removed.json()["theme"]["accent"] == "#c9a46b"
    assert test_client.get(url).status_code == 404


@pytest.mark.e2e
def test_replacing_the_picture_drops_the_old_one(test_client, org):
    first = test_client.post(BACKGROUND, files={"image": ("a.png", _image(color=(10, 10, 10)), "image/png")}, headers=org["admin"]).json()
    second = test_client.post(BACKGROUND, files={"image": ("b.png", _image(color=(40, 10, 60)), "image/png")}, headers=org["admin"]).json()
    old, new = first["theme"]["home"]["background_url"], second["theme"]["home"]["background_url"]
    assert old != new
    assert test_client.get(new).status_code == 200
    assert test_client.get(old).status_code == 404


@pytest.mark.e2e
@pytest.mark.parametrize("name,content,content_type,code", [
    ("bg.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/svg+xml", "theme.image_unsupported"),
    ("bg.gif", b"GIF89a" + b"\x00" * 64, "image/gif", "theme.image_unsupported"),
    ("bg.png", b"<html><script>alert(1)</script></html>", "image/png", "theme.image_invalid"),
    ("bg.png", b"", "image/png", "theme.image_invalid"),
])
def test_files_that_are_not_pictures_are_refused(test_client, org, name, content, content_type, code):
    r = test_client.post(BACKGROUND, files={"image": (name, content, content_type)}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == code
    assert test_client.get(THEME, headers=org["admin"]).json()["theme"]["home"]["background_url"] is None


@pytest.mark.e2e
def test_a_picture_declared_as_one_type_but_holding_another_is_refused(test_client, org):
    buf = BytesIO()
    Image.new("RGB", (32, 32)).save(buf, format="GIF")
    r = test_client.post(BACKGROUND, files={"image": ("bg.png", buf.getvalue(), "image/png")}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "theme.image_unsupported"


@pytest.mark.e2e
def test_an_oversized_upload_is_refused(test_client, org):
    r = test_client.post(BACKGROUND, files={"image": ("bg.png", b"\x89PNG" + b"0" * (5 * 1024 * 1024 + 10), "image/png")}, headers=org["admin"])
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "theme.image_too_large"


@pytest.mark.e2e
@pytest.mark.parametrize("key", ["..%2F..%2Fmain.py", "nope.jpg", "x.png", ".hidden.jpg"])
def test_the_picture_route_serves_only_stored_pictures(test_client, key):
    assert test_client.get(f"/api/general/background/{key}").status_code == 404


@pytest.mark.e2e
def test_reset_removes_everything(test_client, org):
    url = test_client.post(BACKGROUND, files={"image": ("bg.png", _image(), "image/png")}, headers=org["admin"]).json()["theme"]["home"]["background_url"]
    test_client.put(THEME, json={"mode": "dark", "accent": "#c9a46b", "tagline": "Goji"}, headers=org["admin"])

    r = test_client.delete(THEME, headers=org["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["customized"] is False
    assert test_client.get(THEME, headers=org["admin"]).json()["customized"] is False
    assert test_client.get(url).status_code == 404
    # Resetting twice is not an error.
    assert test_client.delete(THEME, headers=org["admin"]).status_code == 200


@pytest.mark.e2e
def test_one_organizations_branding_does_not_reach_another(test_client, org, member, create_organization, monkeypatch):
    from app.settings.config import settings as bow_settings
    monkeypatch.setattr(bow_settings.bow_config.features, "allow_multiple_organizations", True)
    assert test_client.put(THEME, json={"mode": "dark", "accent": "#c9a46b"}, headers=org["admin"]).status_code == 200

    # The same admin owns a second organization: nothing carries over.
    token = org["admin"]["Authorization"].split(" ", 1)[1]
    second_id = create_organization(name=f"Second {uuid.uuid4().hex[:6]}", user_token=token)
    second_headers = _h(token, second_id)
    assert test_client.get(THEME, headers=second_headers).json()["customized"] is False
    assert test_client.put(THEME, json={"accent": "#224466"}, headers=second_headers).status_code == 200
    assert test_client.get(THEME, headers=org["admin"]).json()["theme"]["accent"] == "#c9a46b"

    # A member of the first organization has no way into the second.
    outsider = {**member, "X-Organization-Id": second_id}
    assert test_client.get(THEME, headers=outsider).status_code in (401, 403, 404)
    assert test_client.put(THEME, json={"accent": "#000000"}, headers=outsider).status_code in (401, 403, 404)
    assert test_client.get(THEME, headers=second_headers).json()["theme"]["accent"] == "#224466"


@pytest.mark.e2e
def test_the_current_logo_is_served_by_organization(test_client, org):
    """Dashboards that carry the branding name the organization, not a file:
    the route must follow the logo as it is replaced and removed."""
    url = f"/api/general/logo/{org['id']}"
    assert test_client.get(url).status_code == 404

    first = _image(color=(200, 30, 30), size=(120, 60))
    r = test_client.post("/api/organization/general/icon", files={"icon": ("a.png", first, "image/png")}, headers=org["admin"])
    assert r.status_code == 200, r.text
    served = test_client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    # The dashboard sandbox has an opaque origin and reads the pixels.
    assert served.headers["access-control-allow-origin"] == "*"
    assert Image.open(BytesIO(served.content)).convert("RGB").getpixel((5, 5)) == (200, 30, 30)

    second = _image(color=(20, 40, 220), size=(120, 60))
    assert test_client.post("/api/organization/general/icon", files={"icon": ("b.png", second, "image/png")}, headers=org["admin"]).status_code == 200
    assert Image.open(BytesIO(test_client.get(url).content)).convert("RGB").getpixel((5, 5)) == (20, 40, 220)

    assert test_client.delete("/api/organization/general/icon", headers=org["admin"]).status_code == 200
    assert test_client.get(url).status_code == 404


@pytest.mark.e2e
@pytest.mark.parametrize("org_id", ["nope", "..%2F..%2Fmain.py", "00000000-0000-0000-0000-000000000000", "a" * 200])
def test_the_logo_route_answers_404_for_anything_else(test_client, org_id):
    assert test_client.get(f"/api/general/logo/{org_id}").status_code == 404
