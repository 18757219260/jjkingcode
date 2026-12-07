import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { ArtifactPreview } from './ArtifactPreview';

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: { rasterLayers?: Array<{ url: string }>; onRasterClick?: (lng: number, lat: number) => void }) => (
    <div data-testid="mock-map-viewer" data-tile-url={props.rasterLayers?.[0]?.url ?? ''}>
      <button type="button" onClick={() => props.onRasterClick?.(120.005, 31.005)}>点击矢量瓦片</button>
    </div>
  ),
}));

const sha = 'c'.repeat(64);
const json = (value: unknown) =>
  ({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => value }) as Response;

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 's', sessions: { s: emptySession() } });
  useWorkbenchStore.getState().reset();
});

afterEach(() => {
  useChatStore.getState().bindUser(null);
});

describe('ArtifactPreview Phase 1 audio & PDF rendering', () => {
  it('renders an <audio> player pointing to /media for audio assets', async () => {
    vi.mocked(fetch).mockResolvedValue(
      json({
        kind: 'audio',
        asset: {
          source: 'data',
          id: 'aud1',
          run_id: null,
          session_id: 's',
          filename: 'note.wav',
          content_type: 'audio/wav',
          kind: 'audio',
          size_bytes: 1024,
          sha256: sha,
          metadata: {},
        },
        artifact: null,
        truncated: false,
        reason: '',
      }),
    );

    render(
      <ArtifactPreview
        target={{ key: 'data:aud1', source: 'data', id: 'aud1', sha256: sha, label: 'note.wav', view: {} }}
        epoch={0}
      />,
    );

    const playerRegion = await screen.findByLabelText('音频播放器');
    const audio = playerRegion.querySelector('audio');
    expect(audio).not.toBeNull();
    expect(audio?.getAttribute('src')).toBe(`/api/data-assets/aud1/media?sha256=${sha}`);
  });

  it('defaults renderable PDF documents to page view and toggles cleanly to text view', async () => {
    vi.mocked(fetch).mockResolvedValue(
      json({
        kind: 'document',
        asset: {
          source: 'data',
          id: 'pdf1',
          run_id: null,
          session_id: 's',
          filename: 'report.pdf',
          content_type: 'application/pdf',
          kind: 'document',
          size_bytes: 2048,
          sha256: sha,
          metadata: {},
        },
        artifact: null,
        truncated: false,
        reason: '',
        page: 1,
        page_count: 5,
        text: 'Extracted PDF page text',
        status: 'text_extracted',
        renderable: true,
      }),
    );

    render(
      <ArtifactPreview
        embedded
        target={{ key: 'data:pdf1', source: 'data', id: 'pdf1', sha256: sha, label: 'report.pdf', view: {} }}
        epoch={0}
      />,
    );

    const img = (await screen.findByAltText('report.pdf 第 1 页')) as HTMLImageElement;
    expect(img.getAttribute('src')).toBe(`/api/data-assets/pdf1/pdf-page?page=1&dpi=150&sha256=${sha}`);
    expect(screen.queryByText('Extracted PDF page text')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '文本视图' }));
    await screen.findByText('Extracted PDF page text');
  });

  it('renders non-renderable DOCX text directly without requesting pdf-page or showing page-view toggle', async () => {
    vi.mocked(fetch).mockResolvedValue(
      json({
        kind: 'document',
        asset: {
          source: 'data',
          id: 'doc1',
          run_id: null,
          session_id: 's',
          filename: 'summary.docx',
          content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          kind: 'document',
          size_bytes: 1024,
          sha256: sha,
          metadata: {},
        },
        artifact: null,
        truncated: false,
        reason: '',
        page: 1,
        page_count: 2,
        text: '# Heading One\n\nBody paragraph.',
        status: 'text_extracted',
        renderable: false,
      }),
    );

    render(
      <ArtifactPreview
        embedded
        target={{ key: 'data:doc1', source: 'data', id: 'doc1', sha256: sha, label: 'summary.docx', view: {} }}
        epoch={0}
      />,
    );

    await screen.findByLabelText('文档预览');
    await screen.findByText(/Heading One/);
    expect(screen.queryByRole('button', { name: '页面视图' })).toBeNull();
    expect(screen.queryByAltText('summary.docx 第 1 页')).toBeNull();
  });

  it('renders empty_document state for empty PPTX or DOCX documents', async () => {
    vi.mocked(fetch).mockResolvedValue(
      json({
        kind: 'document',
        asset: {
          source: 'data',
          id: 'ppt1',
          run_id: null,
          session_id: 's',
          filename: 'blank.pptx',
          content_type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
          kind: 'document',
          size_bytes: 512,
          sha256: sha,
          metadata: {},
        },
        artifact: null,
        truncated: false,
        reason: '',
        page: 1,
        page_count: 1,
        text: '',
        status: 'empty_document',
        renderable: false,
      }),
    );

    render(
      <ArtifactPreview
        embedded
        target={{ key: 'data:ppt1', source: 'data', id: 'ppt1', sha256: sha, label: 'blank.pptx', view: {} }}
        epoch={0}
      />,
    );

    await screen.findByLabelText('演示文稿预览');
    await screen.findByText('此页无文本内容。');
  });

  it('renders vector_tiles preview with click-identify and opens in map', async () => {
    const tileId = 'a'.repeat(32);
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/preview')) {
        return json({
          kind: 'vector_tiles',
          asset: {
            source: 'data',
            id: 'vec1',
            run_id: null,
            session_id: 's',
            filename: 'parcels_30k.gpkg',
            content_type: 'application/geopackage+sqlite3',
            kind: 'vector_tiles',
            size_bytes: 12_000_000,
            sha256: sha,
            metadata: {},
          },
          artifact: null,
          truncated: false,
          reason: '',
          info: {
            tile_id: tileId,
            filename: 'parcels_30k.gpkg',
            format: 'gpkg',
            source_crs: 'EPSG:4326',
            bounds_wgs84: [119.5, 32.1, 119.6, 32.2],
            feature_count: 30000,
            vertex_count: 150000,
            geometry_types: ['Polygon'],
            layers: ['parcels'],
            selected_layer: 'parcels',
            fields: [{ name: 'crop_type', kind: 'categorical', distinct_count: 3, legend: [] }],
            outline_min_zoom: 13,
            tile_url: `/api/vector-tiles/${tileId}/{z}/{x}/{y}.png`,
            point_url: `/api/vector-tiles/${tileId}/point`,
            warnings: [],
          },
        });
      }
      return json({
        tile_id: tileId,
        found: true,
        longitude: 120.005,
        latitude: 31.005,
        fid: 108,
        label: '示范田 108',
        area_mu: 4.5,
        geometry: {
          type: 'Polygon',
          coordinates: [[[120.0, 31.0], [120.01, 31.0], [120.01, 31.01], [120.0, 31.01], [120.0, 31.0]]],
        },
        properties: { name: '示范田 108', crop_type: '水稻' },
      });
    });

    render(
      <ArtifactPreview
        target={{ key: 'data:vec1', source: 'data', id: 'vec1', sha256: sha, label: 'parcels_30k.gpkg', view: {} }}
        epoch={0}
      />,
    );

    await screen.findByLabelText('大规模矢量瓦片预览');
    await screen.findByRole('button', { name: '在地图中打开' });
    await screen.findByText(/30,000 个要素 · 瓦片渲染/);

    fireEvent.click(await screen.findByRole('button', { name: '点击矢量瓦片' }));
    await screen.findByLabelText('矢量要素识别结果');
    await screen.findByText('示范田 108');
    await screen.findByText('约 4.5 亩');

    fireEvent.click(screen.getByRole('button', { name: '属性' }));
    await screen.findByText('crop_type');
    await screen.findByText('水稻');
  });
});
