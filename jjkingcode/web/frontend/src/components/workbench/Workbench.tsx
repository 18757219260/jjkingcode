import { useEffect, useState } from 'react';
import { PanelRight } from 'lucide-react';
import { cn } from 'cn';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from '@/components/ui/select';
import { Button } from '@/components/ui/button';
import type { WorkbenchTab } from '@/types/workbench';
import { SkillsTab } from './tabs/SkillsTab';
import { RunsTab } from './tabs/RunsTab';
import { FilesTab } from './tabs/FilesTab';
import { ArtifactsTab } from './tabs/ArtifactsTab';
import { AgriTab } from './tabs/AgriTab';
import { MapTab } from './tabs/MapTab';
import { TrajectoryView } from '@/components/trajectory/TrajectoryView';

export function Workbench() {
  const { activeTab, setActiveTab, scope, setScope, setIsOpen } = useWorkbenchStore();
  const [mapMounted, setMapMounted] = useState(activeTab === 'map');
  useEffect(() => {
    if (activeTab === 'map') setMapMounted(true);
  }, [activeTab]);

  return <aside id="platform-workspace" className="flex h-full min-w-0 flex-col bg-card" aria-label="统一研究工作台">
    <div className="flex h-12 shrink-0 items-center justify-between gap-2 border-b px-3">
      <h2 className="text-sm font-semibold">研究工作台</h2>
      <div className="flex items-center gap-1.5">
        <Select value={scope} onValueChange={(value) => setScope(value as 'session' | 'all')}>
          <SelectTrigger className="h-8 w-28 text-xs" aria-label="工作台数据范围"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="session">当前对话</SelectItem><SelectItem value="all">本人全部</SelectItem></SelectContent>
        </Select>
        <Button variant="ghost" size="icon" className="h-8 w-8" aria-label="收起工作台" title="收起工作台" onClick={() => setIsOpen(false)}>
          <PanelRight className="size-4" />
        </Button>
      </div>
    </div>
    <Tabs value={activeTab} onValueChange={(value) => setActiveTab(value as WorkbenchTab)} className="flex min-h-0 flex-1 flex-col gap-0">
      <TabsList className="m-2 grid h-10 w-auto shrink-0 grid-cols-7" aria-label="工作台标签">
        {([['skills', '技能'], ['runs', '任务'], ['files', '文件'], ['artifacts', '工件'], ['map', '地图'], ['agri', '农事'], ['trajectory', '轨迹']] as const).map(([id, label]) => <TabsTrigger key={id} value={id}>{label}</TabsTrigger>)}
      </TabsList>
      <div className="min-h-0 flex-1 overflow-auto">
        <TabsContent value="skills" className="m-0"><SkillsTab /></TabsContent>
        <TabsContent value="runs" className="m-0"><RunsTab /></TabsContent>
        <TabsContent value="files" className="m-0"><FilesTab /></TabsContent>
        <TabsContent value="artifacts" className="m-0"><ArtifactsTab /></TabsContent>
        {mapMounted && (
          <TabsContent
            value="map"
            forceMount
            hidden={activeTab !== 'map'}
            className={cn("m-0 h-full flex flex-col", activeTab !== 'map' && "hidden")}
          >
            <MapTab />
          </TabsContent>
        )}
        <TabsContent value="agri" className="m-0"><AgriTab /></TabsContent>
        <TabsContent value="trajectory" className="m-0 h-full"><TrajectoryView /></TabsContent>
      </div>
    </Tabs>
  </aside>;
}
