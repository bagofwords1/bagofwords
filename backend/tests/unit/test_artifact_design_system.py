"""The themed artifact runtime (v11): theme registry parity between the prompt
and the sandbox globals, the design gate, the runtime stamp, and the assets
every shell must carry so airgapped deployments render the same kit."""
import re
from pathlib import Path

from app.ai.tools.implementations._artifact_refs import design_errors
from app.ai.tools.implementations._sandbox_context import (
    ARTIFACT_RUNTIME_VERSION,
    ARTIFACT_THEMES,
    SANDBOX_RUNTIME_OBSERVATION,
    SANDBOX_RUNTIME_PROMPT,
)

ROOT = Path(__file__).resolve().parents[3]
GLOBALS = ROOT / "frontend" / "public" / "libs" / "artifact-globals.js"
IFRAME = ROOT / "frontend" / "utils" / "artifactIframe.ts"

THEMED = {"runtime": {"version": ARTIFACT_RUNTIME_VERSION}, "visualizations": []}
LEGACY = {"runtime": {"version": 0}, "visualizations": []}


def test_theme_registry_matches_sandbox_globals():
    src = GLOBALS.read_text(encoding="utf-8")
    for name in ARTIFACT_THEMES:
        assert re.search(r"^\s+%s: \{" % name, src, re.M), f"theme {name} missing from artifact-globals.js"
        assert name in SANDBOX_RUNTIME_PROMPT, f"theme {name} not taught to the planner"
        assert name in SANDBOX_RUNTIME_OBSERVATION
    # The legacy look is applied automatically, never offered as a choice.
    assert "legacy: {" in src
    assert "ledger" in SANDBOX_RUNTIME_PROMPT and "legacy" not in SANDBOX_RUNTIME_PROMPT.split("Built-in themes")[1].split("Overrides")[0]


def test_runtime_version_matches_globals_and_iframe():
    src = GLOBALS.read_text(encoding="utf-8")
    assert f"var RUNTIME_VERSION = {ARTIFACT_RUNTIME_VERSION};" in src
    # The cache-buster must move with the runtime generation so stale copies never serve the new kit.
    assert f"ARTIFACT_GLOBALS_VERSION = '{ARTIFACT_RUNTIME_VERSION}'" in IFRAME.read_text(encoding="utf-8")


def test_custom_apps_do_not_require_a_theme():
    code = '<script type="text/babel">function App() { return <main className="bg-white text-black" />; }</script>'
    assert design_errors(code, THEMED) == []
    assert design_errors("setTheme('ledger');\n" + code, THEMED) == []


def test_design_gate_never_retro_fails_legacy_artifacts():
    code = '<div className="bg-white text-slate-900 border-slate-200 bg-slate-50 text-slate-500 border-slate-100 bg-blue-50" />'
    assert design_errors(code, LEGACY) == []
    assert design_errors(code, {"visualizations": []}) == []


def test_custom_palette_is_not_a_correctness_error():
    code = '<div className="bg-slate-50 text-slate-900 border-slate-200 bg-gray-100 text-gray-500 border-blue-200 bg-blue-500" />'
    assert design_errors(code, THEMED) == []


def test_design_gate_rejects_positional_access_on_themed_runtime():
    code = "setTheme('slate');\nconst rows = data.visualizations[0].rows;"
    errs = design_errors(code, THEMED)
    assert any("by position" in e for e in errs)
    assert design_errors(code, LEGACY) == []


def test_every_shell_loads_the_same_kit():
    """Live iframe, MCP app, standalone sandbox and the headless/export inliner
    must all carry the tailwind config, lucide and the fonts — the artifact
    must look identical wherever it renders, including offline."""
    from app.services import artifact_libs

    assert "artifact-tailwind.js" in artifact_libs._PAGE_LIBS
    assert "lucide.min.js" in artifact_libs._PAGE_LIBS
    assert "artifact-tailwind.js" in artifact_libs._EXPORT_LIBS
    assert "lucide.min.js" in artifact_libs._EXPORT_LIBS
    iframe = IFRAME.read_text(encoding="utf-8")
    for asset in ("artifact-tailwind.js", "lucide.min.js", "artifact-fonts.css"):
        assert asset in iframe, asset
    for shell in ("mcp-artifact-app.html", "artifact-sandbox.html"):
        html = (ROOT / "frontend" / "public" / shell).read_text(encoding="utf-8")
        for asset in ("artifact-tailwind.js", "lucide.min.js", "artifact-fonts.css"):
            assert asset in html, f"{shell} lacks {asset}"


def test_inline_fonts_are_data_uris(tmp_path, monkeypatch):
    from app.services import artifact_libs

    libs = tmp_path / "libs"
    (libs / "fonts").mkdir(parents=True)
    (libs / "artifact-globals.js").write_text("// globals")
    (libs / "fonts" / "x.woff2").write_bytes(b"\x00\x01\x02")
    (libs / "artifact-fonts.css").write_text("@font-face { font-family: 'X'; src: url(/libs/fonts/x.woff2) format('woff2'); }")
    monkeypatch.setattr(artifact_libs, "_CANDIDATE_DIRS", [libs])
    artifact_libs._inline_fonts_css_cached.cache_clear()
    style = artifact_libs.get_inline_fonts_style()
    assert style.startswith("<style>") and "data:font/woff2;base64,AAEC" in style
    assert "/libs/fonts/" not in style
