import { useEffect, useState } from 'react';
import { Clock, FolderOpen, Map, PanelRight, Sparkles, Sprout } from 'lucide-react';
import { cn } from 'cn';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { Select, SelectTrigger, SelectContent, SelectItem, SelectValue } from '@/components/ui/select';
import { Button } from '@/components/ui/button';
import type { WorkbenchTab } from '@/types/workbench';
import { SkillsTab } from './tabs/SkillsTab';
import { RunsTab } from './tabs/RunsTab';
import { FilesTab } from './tabs/FilesTab';
import { AgriTab } from './tabs/AgriTab';
import { MapTab } from './tabs/MapTab';

export function Workbench() {
  const { activeTab, setActiveTab, scope, setScope, setIsOpen } = useWorkbenchStore();
  const [mapMounted, setMapMounted] = useState(activeTab === 'map');
  useEffect(() => {
    if (activeTab === 'map') setMapMounted(true);
  }, [activeTab]);

  return <aside id="platform-workspace" className="flex h-full min-w-0 flex-col bg-card" aria-label="研究工作台">
    <div className="flex h-16 shrink-0 items-center justify-between gap-2 border-b px-4">
      <h2 className="flex items-center gap-2.5 font-serif text-lg font-bold tracking-[0.14em]"><span className="inline-block h-4.5 w-1 rounded-sm bg-seal" aria-hidden="true" />研究工作台</h2>
      <div className="flex items-center gap-1.5">
        <Select value={scope} onValueChange={(value) => setScope(value as 'session' | 'all')}>
          <SelectTrigger className="h-9 w-32 text-sm" aria-label="工作台数据范围"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="session">当前对话</SelectItem><SelectItem value="all">全部记录</SelectItem></SelectContent>
        </Select>
        <Button variant="ghost" size="icon" className="h-8 w-8" aria-label="收起工作台" title="收起工作台" onClick={() => setIsOpen(false)}>
          <PanelRight className="size-4" />
        </Button>
      </div>
    </div>
    <Tabs value={activeTab} onValueChange={(value) => setActiveTab(value as WorkbenchTab)} className="flex min-h-0 flex-1 flex-col gap-0">
      <TabsList variant="line" className="grid h-12 w-full shrink-0 grid-cols-5 gap-1 border-b border-border bg-secondary/50 px-2 py-1.5" aria-label="工作台标签">
        {([
          ['files', '文件', FolderOpen],
          ['runs', '时间线', Clock],
          ['map', '地图', Map],
          ['agri', '农事', Sprout],
          ['skills', '技能', Sparkles],
        ] as const).map(([id, label, Icon]) => (
          <TabsTrigger
            key={id}
            value={id}
            className="h-full rounded-md text-muted-foreground transition-all hover:bg-card/65 hover:text-foreground data-[state=active]:!bg-card data-[state=active]:font-semibold data-[state=active]:text-foreground data-[state=active]:shadow-xs data-[state=active]:ring-1 data-[state=active]:ring-border/80 after:!bottom-0 after:!inset-x-3 after:!h-[2px] after:!rounded-full after:!bg-seal"
          >
            <Icon className="size-3.5 shrink-0" />
            <span className="font-serif text-[14.5px] tracking-wider">{label}</span>
          </TabsTrigger>
        ))}
      </TabsList>
      <div className="min-h-0 flex-1 overflow-hidden">
        <TabsContent value="files" className="m-0 h-full overflow-hidden"><FilesTab /></TabsContent>
        <TabsContent value="runs" className="m-0 h-full overflow-hidden"><RunsTab /></TabsContent>
        {mapMounted && (
          <TabsContent
            value="map"
            forceMount
            hidden={activeTab !== 'map'}
            className={cn("m-0 h-full flex flex-col overflow-hidden", activeTab !== 'map' && "hidden")}
          >
            <MapTab />
          </TabsContent>
        )}
        <TabsContent value="agri" className="m-0 h-full overflow-auto"><AgriTab /></TabsContent>
        <TabsContent value="skills" className="m-0 h-full overflow-auto"><SkillsTab /></TabsContent>
      </div>
    </Tabs>
  </aside>;
}
