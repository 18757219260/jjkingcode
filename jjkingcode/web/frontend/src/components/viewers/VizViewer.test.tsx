import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import type { LatLngBoundsExpression } from 'leaflet';
import type { MapPreviewState } from '@/types/preview';
import type { MapView, RasterInfo, RasterLayer, VizPreview } from '@/generated/protocol';
import * as api from '@/lib/api';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { VizViewer } from './VizViewer';

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: { initialBounds?: LatLngBoundsExpression; initialState?: MapPreviewState; rasterLayers?: { url: string }[] }) => <>
    <output data-testid="map-props">{JSON.stringify({ initialBounds: props.initialBounds ?? null, initialState: props.initialState ?? null })}</output>
    <output data-testid="tile-urls">{JSON.stringify(props.rasterLayers?.map((item) => item.url) ?? [])}</output>
  </>,
}));

const sha256 = 'a'.repeat(64);
const assetId = 'viz-asset';
const rasterId = 'raster-resource';
const rasterLayer = (id: string, sourceId: string): RasterLayer => ({
  id, title: id, type: 'raster', visible: true, opacity: 1,
  source: { type: 'resource', asset_id: sourceId, sha256 },
  rendering: { mode: 'singleband', band: 1, range: [0, 100], palette: 'viridis', unit: 'm' },
});
const layer = rasterLayer('field-raster', rasterId);
const rasterPreview = {
  asset: {
    source: 'artifact', id: assetId, run_id: null, session_id: 's', filename: 'field.viz',
    content_type: 'application/json', kind: 'viz', size_bytes: 256, sha256, metadata: {},
  },
  artifact: null,
  truncated: false,
  reason: '',
  kind: 'viz',
  data: { kind: 'viz.gis.raster', version: 1, payload: layer },
  resources: [{ asset_id: rasterId, filename: 'field.tif', sha256, size_bytes: 128, content_type: 'image/tiff', kind: 'raster' }],
  bundle_sha256: null,
} satisfies VizPreview;
const rasterInfo = (sourceId: string, bounds: RasterInfo['bounds_wgs84'] = [120, 30, 121, 31]): RasterInfo => ({
  filename: `${sourceId}.tif`, asset_id: sourceId, sha256, driver: 'GTiff',
  width: 3, height: 2, pixel_count: 6, crs: 'EPSG:4326',
  bounds: [120, 30, 121, 31], bounds_wgs84: bounds,
  transform: [0.5, 0, 120, 0, -0.5, 31],
  bands: [{ index: 1, dtype: 'uint16', color_interpretation: 'Gray', unit: 'm', scale: 1, offset: 0, nodata: null, nodata_is_nan: false }],
});
const mapPreview = (layers: RasterLayer[], view: MapView = { center: null, bounds: null, zoom: 2 }): VizPreview => ({
  ...rasterPreview,
  data: { kind: 'viz.gis.map', version: 1, payload: {
    title: 'Raster map', basemap: { provider: 'none' }, view, layers,
    options: { fit_bounds: true, show_scale: true, show_properties: true }, annotations: [],
  } },
  resources: layers.map((item) => item.source.type === 'resource' ? {
    asset_id: item.source.asset_id, filename: `${item.source.asset_id}.tif`, sha256,
    size_bytes: 128, content_type: 'image/tiff', kind: 'raster' as const,
  } : null).filter((resource) => resource !== null),
});

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
});
afterEach(() => {
  useChatStore.getState().bindUser(null);
  vi.restoreAllMocks();
});

function mockRasterInfo(responses: Record<string, RasterInfo | Error>) {
  return vi.spyOn(api, 'apiRequest').mockImplementation(async (url) => {
    const sourceId = String(url).split('/resources/')[1]?.split('/')[0];
    const response = responses[sourceId];
    if (response instanceof Error) throw response;
    if (!response) throw new Error(`Unexpected raster-info request: ${String(url)}`);
    return response;
  });
}
function displayedMapProps() {
  return JSON.parse(screen.getByTestId('map-props').textContent ?? 'null') as {
    initialBounds: LatLngBoundsExpression | null;
    initialState: MapPreviewState | null;
  };
}

describe('VizViewer', () => {
  it('passes the resolved fixed display unchanged to the owned tile route', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId) });
    const rendering = { mode: 'fixed', bands: [3, 2, 1], range: [0.02, 0.3], gamma: 1.2,
      calibration: 'metadata', mask: { band: 4, valid_values: [1] } } as const;
    const fixed = { ...rendering, bands: [...rendering.bands], range: [...rendering.range],
      mask: { ...rendering.mask, valid_values: [...rendering.mask.valid_values] } };
    render(<VizViewer preview={mapPreview([{ ...layer, rendering: fixed }])} view={{}} onChange={() => undefined} />);
    const urls: string[] = JSON.parse((await screen.findByTestId('tile-urls')).textContent ?? '[]');
    expect(urls).toHaveLength(1);
    const [path, query] = urls[0].split('?');
    const params = new URLSearchParams(query);
    expect(path).toBe(`/api/artifacts/${assetId}/resources/${rasterId}/raster-tiles/{z}/{x}/{y}.png`);
    expect(params.get('sha256')).toBe(sha256);
    expect(params.get('mode')).toBe('fixed');
    expect(JSON.parse(params.get('display') ?? '{}')).toEqual(fixed);
  });
  it('fits a raster map to verified WGS84 metadata bounds when the declaration has no view bounds', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId) });
    render(<VizViewer preview={rasterPreview} view={{}} onChange={() => undefined} />);

    expect(await screen.findByText('3 × 2 · 6 像元')).not.toBeNull();
    await waitFor(() => expect(displayedMapProps().initialBounds).toEqual([[30, 120], [31, 121]]));
  });

  it('fits multiple visible raster layers to the union of their verified WGS84 bounds', async () => {
    const second = rasterLayer('north-raster', 'north-resource');
    mockRasterInfo({
      [rasterId]: rasterInfo(rasterId, [120, 30, 121, 31]),
      'north-resource': rasterInfo('north-resource', [118, 29, 123, 32]),
    });
    render(<VizViewer preview={mapPreview([layer, second])} view={{}} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps().initialBounds).toEqual([[29, 118], [32, 123]]));
  });

  it('waits for every visible raster before mounting the map with their combined initial bounds', async () => {
    const second = rasterLayer('north-raster', 'north-resource');
    let resolveFirst!: (info: RasterInfo) => void;
    let resolveSecond!: (info: RasterInfo) => void;
    const firstInfo = new Promise<RasterInfo>((resolve) => { resolveFirst = resolve; });
    const secondInfo = new Promise<RasterInfo>((resolve) => { resolveSecond = resolve; });
    vi.spyOn(api, 'apiRequest').mockImplementation((url) => String(url).includes(`/resources/${rasterId}/`)
      ? firstInfo : secondInfo);
    render(<VizViewer preview={mapPreview([layer, second])} view={{}} onChange={() => undefined} />);

    await act(async () => { resolveFirst(rasterInfo(rasterId)); });
    expect(screen.queryByTestId('map-props')).toBeNull();
    await act(async () => { resolveSecond(rasterInfo('north-resource', [118, 29, 123, 32])); });
    await waitFor(() => expect(displayedMapProps().initialBounds).toEqual([[29, 118], [32, 123]]));
  });

  it('preserves explicit declared center and bounds rather than fitting metadata', async () => {
    const metadata = mockRasterInfo({ [rasterId]: rasterInfo(rasterId) });
    const preview = mapPreview([layer], { center: [45, 75], bounds: [10, 20, 30, 40], zoom: 8 });
    render(<VizViewer preview={preview} view={{}} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps()).toEqual({
      initialBounds: [[20, 10], [40, 30]], initialState: { center: [75, 45], zoom: 8 },
    }));
    expect(metadata).toHaveBeenCalled();
  });

  it('uses declared center and zoom while retaining a saved draft map state', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId) });
    const preview = mapPreview([layer], { center: [45, 75], bounds: null, zoom: 8 });
    const draft = { mode: 'point' as const, points: [[120, 30]] };
    render(<VizViewer preview={preview} view={{ map: draft }} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps().initialState).toEqual({
      ...draft, center: [75, 45], zoom: 8,
    }));
  });

  it('preserves a saved map viewport rather than fitting metadata', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId) });
    const savedMap = { center: [31, 120] as [number, number], zoom: 9 };
    render(<VizViewer preview={rasterPreview} view={{ map: savedMap }} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps()).toEqual({ initialBounds: null, initialState: savedMap }));
  });

  it('does not use invalid WGS84 metadata bounds to position the map', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId, [190, 30, 191, 31]) });
    render(<VizViewer preview={rasterPreview} view={{}} onChange={() => undefined} />);

    expect(await screen.findByText('3 × 2 · 6 像元')).not.toBeNull();
    await waitFor(() => expect(displayedMapProps().initialBounds).toBeNull());
  });

  it('uses no guessed bounds and finishes loading when metadata has unknown WGS84 bounds', async () => {
    mockRasterInfo({ [rasterId]: rasterInfo(rasterId, null) });
    render(<VizViewer preview={rasterPreview} view={{}} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps().initialBounds).toBeNull());
    expect(screen.queryByText('读取并核对不可变地图资源…')).toBeNull();
  });

  it('uses no guessed bounds and finishes loading when raster metadata cannot be fetched', async () => {
    mockRasterInfo({ [rasterId]: new Error('metadata unavailable') });
    render(<VizViewer preview={rasterPreview} view={{}} onChange={() => undefined} />);

    await waitFor(() => expect(displayedMapProps().initialBounds).toBeNull());
    expect(screen.queryByText('读取并核对不可变地图资源…')).toBeNull();
  });
});
