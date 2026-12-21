const HEADER_SIZE = 8
const MAX_JPEG_BYTES = 256 * 1024

export function readFrame(data: unknown, after: number) {
  if (!(data instanceof ArrayBuffer) || data.byteLength < HEADER_SIZE + 2 ||
      data.byteLength > HEADER_SIZE + MAX_JPEG_BYTES) {
    throw new Error('Invalid media size or type')
  }
  const tic = Number(new DataView(data).getBigUint64(0))
  const bytes = new Uint8Array(data, HEADER_SIZE)
  if (!Number.isSafeInteger(tic) || tic <= after || bytes[0] !== 0xff || bytes[1] !== 0xd8) {
    throw new Error('Invalid frame header or JPEG')
  }
  return { tic, jpeg: new Blob([bytes], { type: 'image/jpeg' }) }
}

export async function drawFrame(
  jpeg: Blob,
  context: CanvasRenderingContext2D,
  current: () => boolean,
) {
  const bitmap = await createImageBitmap(jpeg)
  try {
    if (!current()) return false
    if (bitmap.width !== context.canvas.width || bitmap.height !== context.canvas.height) {
      throw new Error('Unexpected frame dimensions')
    }
    context.drawImage(bitmap, 0, 0)
    return true
  } finally {
    bitmap.close()
  }
}

export class Samples {
  private values: number[] = []
  private next = 0

  add(value: number) {
    this.values[this.next] = value
    this.next = (this.next + 1) % 600
  }

  summary(decimals = 2) {
    if (this.values.length === 0) return '—'
    const sorted = this.values.toSorted((a, b) => a - b)
    const percentile = (p: number) => sorted[Math.ceil(sorted.length * p) - 1].toFixed(decimals)
    return `${percentile(0.5)} / ${percentile(0.95)} (n=${sorted.length})`
  }
}
