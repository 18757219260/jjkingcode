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
        'inline-flex flex-wrap items-center gap-0.5 rounded-lg border border-border/60 bg-muted/75 p-0.5',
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
              'inline-flex items-center justify-center gap-1.5 font-medium whitespace-nowrap transition-[color,background-color,box-shadow] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/40',
              size === 'sm' ? 'h-7 rounded-md px-2.5 text-xs' : 'h-7.5 rounded-md px-3 text-xs',
              active
                ? 'bg-card text-foreground shadow-[0_1px_2px_rgba(25,24,21,0.06)] dark:shadow-none'
                : 'text-muted-foreground hover:text-foreground',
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
