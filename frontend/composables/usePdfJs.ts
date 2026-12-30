/**
 * The vendored pdf.js (scripts/download-vendor-libs.sh), loaded on first use.
 *
 * Same build and same files the dashboard sandbox uses for <BowFile>, so the
 * app bundle gains nothing and it works offline. One worker is shared by every
 * document on the page: a conversation can show many files.
 */
const LIB_URL = '/libs/pdf.min.js'
const WORKER_URL = '/libs/pdf.worker.min.js'

let loading: Promise<any> | null = null
let sharedWorker: any = null

function loadLib(): Promise<any> {
  const present = (window as any).pdfjsLib
  if (present) return Promise.resolve(present)
  if (!loading) {
    loading = new Promise<any>((resolve, reject) => {
      const script = document.createElement('script')
      script.src = LIB_URL
      script.onload = () => {
        const lib = (window as any).pdfjsLib
        if (lib) resolve(lib)
        else reject(new Error('pdf.js did not load'))
      }
      script.onerror = () => { script.remove(); reject(new Error('pdf.js could not be fetched')) }
      document.head.appendChild(script)
    }).catch((e) => { loading = null; throw e })
  }
  return loading
}

export function usePdfJs() {
  /** Start opening a document; the caller owns the task and must destroy() it. */
  async function openPdf(data: Uint8Array): Promise<{ lib: any; task: any }> {
    const lib = await loadLib()
    lib.GlobalWorkerOptions.workerSrc = WORKER_URL
    if (!sharedWorker || sharedWorker.destroyed) sharedWorker = new lib.PDFWorker()
    // isEvalSupported must stay false: this pdf.js version can otherwise be
    // made to run script from a crafted font, here in the app's own origin.
    return { lib, task: lib.getDocument({ data, worker: sharedWorker, isEvalSupported: false }) }
  }

  return { openPdf }
}
