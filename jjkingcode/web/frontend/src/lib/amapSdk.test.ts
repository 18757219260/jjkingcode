import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAmapFixture } from '@/test/amapFixture';
import type { AmapLaunch } from '@/generated/protocol';

const launch: AmapLaunch = { session_id: 's', provider: 'amap-vector', revision: 'a'.repeat(32), public_key: 'SYNTHETIC_PUBLIC_KEY',
  service_host: `/api/map-amap/s/amap-vector/${'a'.repeat(32)}/_AMapService`, expires_at: Date.now() / 1000 + 3600 };
afterEach(() => {
  delete window.AMap; delete window._AMapSecurityConfig;
  document.querySelectorAll('script[data-amap-official-sdk]').forEach((node) => node.remove());
  vi.useRealTimers(); vi.resetModules();
});

describe('official SDK loading is explicit and bound to one page configuration', () => {
  it('does not load on module import; sets only proxy address before the official keyed script', async () => {
    const { loadAmap } = await import('./amapSdk');
    expect(document.querySelector('script[data-amap-official-sdk]')).toBeNull();
    const sdk = createAmapFixture().sdk, pending = loadAmap(launch);
    const script = document.querySelector<HTMLScriptElement>('script[data-amap-official-sdk]')!;
    const url = new URL(script.src);
    expect(url.origin).toBe('https://webapi.amap.com'); expect(url.pathname).toBe('/maps');
    expect(url.searchParams.get('v')).toBe('2.0'); expect(url.searchParams.get('key')).toBe(launch.public_key);
    expect(window._AMapSecurityConfig).toEqual({ serviceHost: new URL(launch.service_host, window.location.origin).href });
    expect('securityJsCode' in window._AMapSecurityConfig!).toBe(false);
    window.AMap = sdk; script.dispatchEvent(new Event('load'));
    await expect(pending).resolves.toBe(sdk);
    await expect(loadAmap(launch)).resolves.toBe(sdk);
    expect(document.querySelectorAll('script[data-amap-official-sdk]')).toHaveLength(1);
    await expect(loadAmap({ ...launch, public_key: 'ANOTHER_PUBLIC_KEY' })).rejects.toThrow('不能安全热切换');
    await expect(loadAmap({ ...launch, revision: 'b'.repeat(32) })).rejects.toThrow('不能安全热切换');
    expect(document.querySelectorAll('script[data-amap-official-sdk]')).toHaveLength(1);
  });
  it('refuses to overwrite a pre-existing SDK or global security configuration', async () => {
    const { loadAmap } = await import('./amapSdk'); window._AMapSecurityConfig = { serviceHost: '/unknown' };
    await expect(loadAmap(launch)).rejects.toThrow('未知来源');
    expect(document.querySelector('script[data-amap-official-sdk]')).toBeNull();
  });
  it('fails once without automatic retry or bare tile fallback on script errors', async () => {
    const { loadAmap } = await import('./amapSdk'), pending = loadAmap(launch);
    const expected = expect(pending).rejects.toThrow('加载失败');
    document.querySelector('script[data-amap-official-sdk]')!.dispatchEvent(new Event('error'));
    await expected; await expect(loadAmap(launch)).rejects.toThrow('加载失败');
    expect(document.querySelector('script[data-amap-official-sdk]')).toBeNull();
  });
  it('has a finite load timeout and does not accept late readiness', async () => {
    vi.useFakeTimers(); const { loadAmap } = await import('./amapSdk'), pending = loadAmap(launch);
    const expected = expect(pending).rejects.toThrow('加载超时');
    vi.advanceTimersByTime(15000); await expected;
    expect(document.querySelector('script[data-amap-official-sdk]')).toBeNull();
  });
  it('rejects mismatched owner revision and proxy URL before requesting third-party code', async () => {
    const { parseAmapLaunch } = await import('./amapSdk');
    expect(() => parseAmapLaunch(launch, 'other', launch.provider, launch.revision)).toThrow();
    expect(() => parseAmapLaunch({ ...launch, service_host: 'https://other.invalid' }, 's', launch.provider, launch.revision)).toThrow();
    expect(() => parseAmapLaunch({ ...launch, security_key: 'SHOULD_NEVER_APPEAR' }, 's', launch.provider, launch.revision)).toThrow();
  });
});
