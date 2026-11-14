import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { FeatureCollection } from 'geojson';
import { MapViewer, type MapViewerProps } from './MapViewer';

vi.mock('./LeafletMapViewer', () => ({
  LeafletMapViewer: ({ sessionId }: MapViewerProps) => <div aria-label="Leaflet engine">{sessionId}</div>,
}));
vi.mock('./AmapMapViewer', () => ({
  AmapMapViewer: ({ sessionId }: MapViewerProps) => <div aria-label="AMap engine">{sessionId}</div>,
}));

describe('lazy map engine routing', () => {
  it('loads the requested renderer and preserves the public viewer interface', async () => {
    const geoJson: FeatureCollection = { type: 'FeatureCollection', features: [] };
    const props: MapViewerProps = { geoJson, sessionId: 's1' };
    const view = render(<MapViewer {...props} />);
    expect((await screen.findByLabelText('Leaflet engine')).textContent).toBe('s1');
    view.rerender(<MapViewer {...props} basemap={{ renderer: 'amap' } as MapViewerProps['basemap']} />);
    expect((await screen.findByLabelText('AMap engine')).textContent).toBe('s1');
    expect(screen.queryByLabelText('Leaflet engine')).toBeNull();
    view.rerender(<MapViewer {...props} />);
    expect((await screen.findByLabelText('Leaflet engine')).textContent).toBe('s1');
    expect(screen.queryByLabelText('AMap engine')).toBeNull();
  });
});
