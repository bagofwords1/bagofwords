/** Zoom steps for PdfViewer. 1 is the page's width fitted to the frame. */
export const PDF_ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]

/** The next step up or down; the current value at either end. */
export function stepPdfZoom(zoom: number, direction: 1 | -1): number {
  const next = direction > 0
    ? PDF_ZOOM_STEPS.find((s) => s > zoom)
    : [...PDF_ZOOM_STEPS].reverse().find((s) => s < zoom)
  return next ?? zoom
}

/**
 * Canvas pixels per CSS pixel. Sharp on dense screens, but bounded: iOS Safari
 * draws nothing at all on a canvas over ~16.7M pixels, which a zoomed-in page
 * at 3x density passes easily.
 */
export const MAX_PDF_CANVAS_PIXELS = 12_000_000
export function pdfPixelRatio(cssWidth: number, cssHeight: number, density: number): number {
  const area = cssWidth * cssHeight
  if (!(area > 0)) return 1
  return Math.min(Math.max(density || 1, 1), Math.sqrt(MAX_PDF_CANVAS_PIXELS / area))
}
