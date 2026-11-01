import { Hexagon, Spline, MapPin, Globe, Loader2, X, AlertCircle, Layers } from 'lucide-react';
import { useMapStore } from '@/store/useMapStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { mapSummary } from '@/lib/maps';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

export function MapReference({ sid }: { sid: string | null }) {
  const draft = useMapStore((state) => sid ? state.sessions[sid] : undefined);
  if (!sid || !draft) return null;
  const references = draft.references?.length
    ? draft.references
    : (draft.reference ? [draft.reference] : []);
  if (!references.length && !draft.pending) return null;

  return (
    <TooltipProvider delayDuration={300}>
      <div className="flex flex-wrap items-center gap-2 py-0.5" aria-label="本轮地图引用">
        {references.map((selection) => {
          const count = selection?.packet?.feature_count ?? 0;
          let Icon = Globe;
          let typeLabel = 'GIS 地图';
          if (count > 1) {
            Icon = Layers;
            typeLabel = '要素集合';
          } else if (selection.geomType === 'Polygon' || selection.geomType === 'MultiPolygon') {
            Icon = Hexagon;
            typeLabel = '多边形选区';
          } else if (selection.geomType === 'LineString' || selection.geomType === 'MultiLineString') {
            Icon = Spline;
            typeLabel = '折线路径';
          } else if (selection.geomType === 'Point' || selection.geomType === 'MultiPoint') {
            Icon = MapPin;
            typeLabel = '标注点';
          }

          return (
            <Tooltip key={selection.packet.reference.packet_id}>
              <TooltipTrigger asChild>
                <div
                  data-map-reference={selection.packet.reference.packet_id}
                  className="group inline-flex items-center gap-1.5 rounded-full border border-primary/20 bg-primary/5 px-2.5 py-1 text-xs text-foreground transition-colors hover:bg-primary/10 select-none cursor-pointer"
                  onClick={() => useWorkbenchStore.getState().setActiveTab('map')}
                >
                  <Icon className="h-3.5 w-3.5 shrink-0 text-primary" />
                  <span className="font-semibold text-primary">{typeLabel}</span>
                  <span className="text-muted-foreground">·</span>
                  <span className="max-w-[280px] truncate text-foreground font-medium">
                    {mapSummary(selection.packet)}
                  </span>
                  <Button
                    size="icon-xs"
                    variant="ghost"
                    aria-label="取消地图引用"
                    className="ml-0.5 h-4 w-4 rounded-full p-0 text-muted-foreground hover:bg-destructive/15 hover:text-destructive transition-colors"
                    onClick={(e) => {
                      e.stopPropagation();
                      useMapStore.getState().removeReference(sid, selection.packet.reference.packet_id);
                    }}
                  >
                    <X className="h-3 w-3" />
                  </Button>
                </div>
              </TooltipTrigger>
              <TooltipContent side="top" className="max-w-xs text-xs space-y-1">
                <p className="font-mono text-[10px] break-all">SHA-256: {selection.packet.reference.sha256}</p>
                <p className="text-[11px] text-muted-foreground">点击可在右侧工作台查看/编辑此地图要素</p>
              </TooltipContent>
            </Tooltip>
          );
        })}

        {draft.pending && (
          draft.creating ? (
            <div
              role="status"
              className="inline-flex items-center gap-1.5 rounded-full border bg-muted/60 px-2.5 py-1 text-xs text-muted-foreground select-none"
            >
              <Loader2 className="h-3 w-3 animate-spin text-primary" />
              <span>正在固定地图快照，完成前不会发送旧地图。</span>
            </div>
          ) : (
            <div
              role="status"
              className="inline-flex items-center gap-1.5 rounded-full border border-destructive/30 bg-destructive/5 px-2.5 py-1 text-xs text-destructive"
            >
              <AlertCircle className="h-3 w-3 shrink-0" />
              <span className="max-w-[200px] truncate">
                {draft.error || '地图创建结果待核实，原请求编号和快照已保留；重试不会改用当前画布。'}
              </span>
              <Button
                size="sm"
                variant="ghost"
                className="h-5 px-1.5 text-[11px] text-destructive hover:bg-destructive/10"
                onClick={() => { void useMapStore.getState().quote(sid); }}
              >
                重试
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label="放弃等待"
                className="h-4 w-4 rounded-full p-0 text-destructive/70 hover:bg-destructive/15 hover:text-destructive"
                onClick={() => useMapStore.getState().discardPending(sid)}
              >
                <X className="h-3 w-3" />
              </Button>
            </div>
          )
        )}
      </div>
    </TooltipProvider>
  );
}
