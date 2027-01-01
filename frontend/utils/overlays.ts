// What an open modal, menu, popover, picker or full-screen backdrop looks like
// in the DOM. Escape belongs to the overlay while one is on screen.
const OVERLAYS = [
    '[role="dialog"]',
    '[role="alertdialog"]',
    '[aria-modal="true"]',
    '[role="menu"]',
    '[role="listbox"]',
    '[id^="headlessui-popover-panel"]',
    '.fixed.inset-0',
].join(',')

export function isOverlayOpen(): boolean {
    return Array.from(document.querySelectorAll(OVERLAYS)).some(el => el.getClientRects().length > 0)
}
