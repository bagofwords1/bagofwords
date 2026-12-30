import assert from 'node:assert/strict'
import { PDF_ZOOM_STEPS, MAX_PDF_CANVAS_PIXELS, stepPdfZoom, pdfPixelRatio } from '../../utils/pdfZoom.ts'

// Opens at 100% (page width = frame width) and moves one step either way.
assert.equal(stepPdfZoom(1, 1), 1.25)
assert.equal(stepPdfZoom(1, -1), 0.75)
// Stops at the ends: the value does not change, which is what disables a button.
assert.equal(stepPdfZoom(PDF_ZOOM_STEPS.at(-1), 1), PDF_ZOOM_STEPS.at(-1))
assert.equal(stepPdfZoom(PDF_ZOOM_STEPS[0], -1), PDF_ZOOM_STEPS[0])

// Sharp at the screen's density, until the canvas would pass the limit above
// which iOS draws nothing.
assert.equal(pdfPixelRatio(360, 509, 3), 3)
const zoomed = pdfPixelRatio(1440, 2036, 3)
assert(zoomed < 3 && 1440 * 2036 * zoomed ** 2 <= MAX_PDF_CANVAS_PIXELS * 1.001)
assert.equal(pdfPixelRatio(0, 0, 3), 1)

console.log('pdfZoom: ok')
