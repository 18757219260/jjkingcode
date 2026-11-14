import type { MapLocation } from '@/types/map';

/** Both map engines display provider-supplied place names as text, never HTML. */
export function createLocationLabel(location: Pick<MapLocation, 'description' | 'address'>, variant: 'popup' | 'marker'): HTMLDivElement {
  const marker = variant === 'marker';
  const label = document.createElement('div');
  label.style.cssText = marker
    ? 'background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;padding:8px 12px;box-shadow:0 4px 12px rgba(0,0,0,0.15);min-width:180px;max-width:280px;margin-bottom:6px;'
    : 'padding:4px 2px;min-width:180px;font-family:inherit;';
  const title = document.createElement('div');
  title.style.cssText = `font-weight:600;font-size:${marker ? 13 : 14}px;color:#0f172a;line-height:1.4;`;
  title.textContent = location.description;
  label.append(title);
  if (location.address) {
    const address = document.createElement('div');
    address.style.cssText = `font-size:${marker ? 11 : 12}px;color:#64748b;margin-top:${marker ? 2 : 4}px;line-height:1.3;`;
    address.textContent = location.address;
    label.append(address);
  }
  return label;
}
