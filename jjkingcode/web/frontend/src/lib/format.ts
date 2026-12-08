export function formatBytes(bytes: number | null | undefined, emptyLabel = '—'): string {
  if (bytes == null) return emptyLabel;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export const PREVIEWABLE_IMAGE_RE = /\.(png|jpe?g|webp|gif|bmp)$/i;

export function isPreviewableImageFilename(name: string): boolean {
  return PREVIEWABLE_IMAGE_RE.test(name);
}
