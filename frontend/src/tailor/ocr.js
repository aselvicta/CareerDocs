/**
 * Read the text in a photo or screenshot of a job advert, in the browser.
 * tesseract.js (and its English model, ~10 MB, cached by the browser after the
 * first use) is only downloaded when someone actually uploads an image.
 */
export const IMAGE_RE = /\.(png|jpe?g|webp|gif|bmp)$/i

export function isImage(file) {
  return !!file && (/^image\//.test(file.type) || IMAGE_RE.test(file.name || ''))
}

export async function readImageText(file, onProgress = () => {}) {
  const { createWorker } = await import('tesseract.js')
  onProgress(0.05)
  const worker = await createWorker('eng', 1, {
    logger: m => {
      if (m.status === 'recognizing text') onProgress(0.3 + 0.7 * (m.progress || 0))
      else if (m.status?.startsWith('loading')) onProgress(0.05 + 0.25 * (m.progress || 0))
    },
  })
  try {
    const { data } = await worker.recognize(file)
    return String(data?.text || '')
      .replace(/[ \t]+/g, ' ')
      .replace(/\n{3,}/g, '\n\n')
      .trim()
  } finally {
    await worker.terminate()
  }
}
