import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Eye, FilePenLine, Hand, ShieldAlert, ShieldCheck } from 'lucide-react';
import { useActiveChat } from '@/store/useChatStore';
import { useConfigStore } from '@/store/useConfigStore';

export type PermissionModeValue = 'plan' | 'manual' | 'auto' | 'accept-edits' | 'accept-all';

type PermissionModeIcon = 'eye' | 'hand' | 'shield-check' | 'file-pen' | 'shield-alert';

interface PermissionModeOption {
  value: PermissionModeValue;
  label: string;
  description: string;
  icon: PermissionModeIcon;
}

const PERMISSION_OPTIONS: PermissionModeOption[] = [
  {
    value: 'plan',
    label: '只读规划',
    description: '只看文件、查信息和写计划，禁止改项目文件或跑脚本',
    icon: 'eye',
  },
  {
    value: 'manual',
    label: '手动确认',
    description: '读文件、改文件、跑命令前都会弹窗询问',
    icon: 'hand',
  },
  {
    value: 'auto',
    label: '自动判断',
    description: '查看、新建文件和安全命令直接跑，改旧文件或其他命令先询问',
    icon: 'shield-check',
  },
  {
    value: 'accept-edits',
    label: '自动写文件',
    description: '读写和修改项目文件自动放行，运行非只读命令前先询问',
    icon: 'file-pen',
  },
  {
    value: 'accept-all',
    label: '完全放行',
    description: '常规读写与命令全自动执行，高危禁令与强制确认项除外',
    icon: 'shield-alert',
  },
];

function renderModeIcon(icon: PermissionModeIcon, className = 'h-4 w-4 shrink-0') {
  switch (icon) {
    case 'eye':
      return <Eye className={className} />;
    case 'hand':
      return <Hand className={className} />;
    case 'file-pen':
      return <FilePenLine className={className} />;
    case 'shield-alert':
      return <ShieldAlert className={className} />;
    case 'shield-check':
    default:
      return <ShieldCheck className={className} />;
  }
}

export function PermissionModePicker() {
  const chat = useActiveChat();
  const sid = chat.activeSessionId;
  const config = useConfigStore((state) => (sid ? state.bySession[sid] : undefined));

  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const currentMode = (config?.permission_mode as PermissionModeValue | undefined) ?? 'auto';
  const currentOption =
    PERMISSION_OPTIONS.find((item) => item.value === currentMode) ?? PERMISSION_OPTIONS[2];

  useEffect(() => {
    if (!open || !sid) return;
    if (!useConfigStore.getState().bySession[sid]) {
      useConfigStore.getState().fetchConfig(sid).catch(() => {});
    }
  }, [open, sid]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const handleSelect = async (mode: PermissionModeValue) => {
    if (saving) return;
    setSaving(true);
    try {
      const targetSid = sid ?? (await chat.ensureSession());
      await useConfigStore.getState().updateConfig(targetSid, 'permission_mode', mode);
      setOpen(false);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-label="切换权限模式"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className={`inline-flex h-7 @sm:h-8 shrink-0 items-center gap-1 @sm:gap-1.5 whitespace-nowrap rounded-lg px-1.5 @sm:px-2 text-xs @sm:text-[13px] font-medium transition-colors cursor-pointer ${
          currentOption.value === 'accept-all'
            ? 'bg-destructive/10 text-destructive hover:bg-destructive/15'
            : 'text-foreground/85 hover:bg-muted/60 hover:text-foreground'
        }`}
      >
        {renderModeIcon(
          currentOption.icon,
          `h-3.5 w-3.5 @sm:h-4 @sm:w-4 shrink-0 ${currentOption.value === 'accept-all' ? '' : 'text-muted-foreground'}`,
        )}
        <span className="whitespace-nowrap">{currentOption.label}</span>
        <ChevronDown
          className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`}
        />
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label="权限模式"
          className="absolute left-0 bottom-full z-50 mb-2 w-44 rounded-xl border border-border/90 bg-popover p-1.5 text-popover-foreground shadow-[0_10px_28px_-10px_rgba(25,24,21,0.18)]"
        >
          <div className="px-2.5 py-1 text-xs font-medium text-muted-foreground">
            权限模式
          </div>
          <div className="flex flex-col gap-0.5">
            {PERMISSION_OPTIONS.map((option) => {
              const active = option.value === currentOption.value;
              const isAcceptAll = option.value === 'accept-all';
              return (
                <button
                  key={option.value}
                  type="button"
                  title={option.description}
                  disabled={saving}
                  onClick={() => void handleSelect(option.value)}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] transition-colors duration-150 ${
                    active
                      ? 'bg-secondary font-medium text-foreground'
                      : isAcceptAll
                      ? 'text-destructive hover:bg-destructive/10'
                      : 'text-foreground/90 hover:bg-muted/75 hover:text-foreground'
                  }`}
                >
                  <span
                    data-icon={option.icon}
                    className={
                      isAcceptAll
                        ? 'text-destructive'
                        : active
                        ? 'text-seal'
                        : 'text-muted-foreground'
                    }
                  >
                    {renderModeIcon(option.icon)}
                  </span>
                  <span className="min-w-0 flex-1 truncate">{option.label}</span>
                  {active ? <Check className="h-3.5 w-3.5 shrink-0 text-seal" /> : null}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
