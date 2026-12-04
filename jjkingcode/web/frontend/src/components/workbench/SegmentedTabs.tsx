import type { ReactNode } from 'react';
import { cn } from 'cn';

export interface SegmentedTabOption<T extends string> {
  id: T;
  label: string;
  icon?: ReactNode;
}

/** Crisp ink-and-paper segmented switcher for workbench subviews. */
export function SegmentedTabs<T extends string>({
  value,
  onChange,
  options,
  ariaLabel,
  size = 'md',
  className,
}: {
  value: T;
  onChange: (value: T) => void;
  options: ReadonlyArray<SegmentedTabOption<T>>;
  ariaLabel: string;
  size?: 'sm' | 'md';
  className?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={cn(
        'inline-flex flex-wrap items-center gap-1',
        className,
      )}
    >
      {options.map((option) => {
        const active = value === option.id;
        return (
          <button
            key={option.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(option.id)}
            className={cn(
              'inline-flex items-center justify-center gap-1.5 font-medium whitespace-nowrap transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/40',
              size === 'sm' ? 'h-7 rounded-md px-2.5 text-xs' : 'h-8 rounded-lg px-3 text-[13px]',
              active
                ? 'bg-secondary text-foreground'
                : 'text-foreground/75 hover:bg-muted/70 hover:text-foreground',
            )}
          >
            {option.icon && (
              <span className={cn('inline-flex shrink-0 items-center', active ? 'text-seal' : 'text-muted-foreground')}>
                {option.icon}
              </span>
            )}
            <span>{option.label}</span>
          </button>
        );
      })}
    </div>
  );
}
