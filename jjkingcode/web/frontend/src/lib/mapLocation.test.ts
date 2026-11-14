import { describe, expect, it } from 'vitest';
import { createLocationLabel } from './mapLocation';

describe.each(['popup', 'marker'] as const)('%s place label', (variant) => {
  it('renders provider text literally without creating HTML or event handlers', () => {
    const description = '<img src=x onerror="alert(1)"> & <svg onload="alert(2)">';
    const address = '<script>alert(3)</script><a href="javascript:alert(4)">地点</a>';
    const label = createLocationLabel({ description, address }, variant);
    expect(label.children[0].textContent).toBe(description);
    expect(label.children[1].textContent).toBe(address);
    expect(label.querySelector('img,svg,script,a,iframe,style')).toBeNull();
    for (const element of label.querySelectorAll('*')) {
      expect([...element.attributes].some((attribute) => /^on/i.test(attribute.name))).toBe(false);
    }
  });

  it('keeps Unicode text and omits an absent address', () => {
    const label = createLocationLabel({ description: '水稻试验田 <一号> & 北区' }, variant);
    expect(label.textContent).toBe('水稻试验田 <一号> & 北区');
    expect(label.children).toHaveLength(1);
  });
});
