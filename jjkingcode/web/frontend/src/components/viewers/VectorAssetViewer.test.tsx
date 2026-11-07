import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { FeatureCollection } from 'geojson';
import { useChatStore } from '@/store/useChatStore';
import { emptySession } from '@/store/chatReducer';
import { VectorAssetViewer } from './VectorAssetViewer';

vi.mock('@/components/viewers/MapViewer', () => ({
  MapViewer: (props: { geoJson: FeatureCollection; sessionId?: string; basemap?: unknown }) => (
    <div data-testid="mock-map-viewer">
      <span>要素数量: {props.geoJson.features.length}</span>
      <span data-testid="map-session">{props.sessionId ?? ''}</span>
    </div>
  ),
}));

vi.mock('@/components/workbench/BasemapControls', () => ({
  BasemapControls: (props: { sid: string; selected: unknown; onSelect: (v: unknown) => void }) => (
    <div data-testid="mock-basemap-controls">
      <span>底图会话: {props.sid}</span>
      <button onClick={() => props.onSelect({ provider: 'amap-vector', title: '高德矢量' })}>
        选择底图
      </button>
    </div>
  ),
}));

const mockData: FeatureCollection = {
  type: 'FeatureCollection',
  features: [
    {
      type: 'Feature',
      properties: { name: '地块A' },
      geometry: { type: 'Point', coordinates: [118.3, 32.3] },
    },
  ],
};

beforeEach(() => {
  useChatStore.getState().bindUser(null);
  useChatStore.getState().bindUser(1);
  useChatStore.setState({ activeSessionId: 'sess-123', sessions: { 'sess-123': emptySession() } });
});

afterEach(() => {
  useChatStore.getState().bindUser(null);
  vi.restoreAllMocks();
});

describe('VectorAssetViewer', () => {
  it('renders BasemapControls and passes basemap and session to MapViewer', async () => {
    render(<VectorAssetViewer data={mockData} />);

    expect(screen.getByTestId('mock-basemap-controls')).toBeDefined();
    expect(screen.getByText('底图会话: sess-123')).toBeDefined();
    expect(screen.getByTestId('mock-map-viewer')).toBeDefined();
    expect(screen.getByText('要素数量: 1')).toBeDefined();
    expect(screen.getByTestId('map-session').textContent).toBe('sess-123');
  });
});
