# Feedback loop: chart images on WhatsApp and Slack

Report: chart images on WhatsApp look bad (overlapping five-decimal labels, raw
column names, tilted names, one series only) and can't be recoloured.

Cause: they were drawn by a separate matplotlib function, not by the chart code
of the report. Now `frontend/utils/figureChart.ts` draws both: `ChatFigure.vue`
in a report, and `frontend/utils/chartImage.ts` (bundled to
`frontend/public/libs/chart-image.js`) in a headless browser started by
`backend/app/services/chart_image_service.py`.

## Loop

```bash
export WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:8099 BOW_CHROMIUM_EXECUTABLE=/opt/pw-browsers/chromium
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo   # then configure an LLM
uv run python ../tools/agent/whatsapp_chart_live.py /tmp/wa \
  "Total revenue by billing country as a bar chart, green bars, Canada in red"
```

Look at `/tmp/wa/image_*.png` and `messages.jsonl`. The backend log has a line
`chart image: bar_chart drawn in 1.8s`.

After changing `figureModel.ts`, `figureChart.ts` or `chartImage.ts`, rebuild the
bundle (`cd frontend && node scripts/build-chart-image.mjs`);
`tests/unit/chartImage.mjs` fails while it is out of date.

## Checked

- The question above: green bars, Canada red, dollar values, all 24 countries.
  The colours are in the visualization's `view` (`palette.custom`, `valueColors`).
- Bar (Hebrew and English), grouped, horizontal grouped, line, pie, heatmap and
  scatter with made-up rows. A radar chart has no image: a report link is sent.
