# Requested documents hidden in completed report activity

A completed answer can name a document while the only preview sits behind two closed controls.

## Root cause

The report hides completed steps in frontend/composables/useRunFold.ts:111. The file card in frontend/components/tools/ReadFileTool.vue:7 also starts closed. A plain answer without a figure marker previously had no way to distinguish a requested preview from routine background reading.

## Deterministic reproduction

From the repository root, with development dependencies installed, run

```sh
(cd backend && TESTING=true uv run pytest -q tests/unit/test_citations.py -k request_a_preview)
(cd frontend && node tests/unit/useCitations.mjs)
```

With the new test on the base implementation the planner assertion for `show_in_answer` fails. The browser fixture used a synthetic PDF and a successful saved read with that argument set to true, followed by plain final prose. With activity closed, Chrome showed zero visible PDF frames at 390 and 1280 pixels.

## Fix and verification

The web planner can select a PDF or image for presentation. The report reads the selection from tool arguments and reuses FilePreview after a successful answer. frontend/composables/useCitations.ts:220 skips background reads, repeated files and figures already visible in the answer. A citation chip alone still allows a preview.

The same saved report shows one visible PDF frame at both widths. See media/pr/inline-document-preview for screenshots. The browser check uses a seeded tool call, so it does not measure how consistently a live model selects the argument.
