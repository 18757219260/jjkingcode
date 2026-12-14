import { Bot, Cpu, Globe, Server, Sparkles } from 'lucide-react';
import type { ProviderHealthTone } from '@/lib/providerHealth';

function renderGlyph(provider: string) {
  switch (provider) {
    case 'deepseek':
      // Minimal sonar wave / constellation mark
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path
            d="M3.5 11.5c2.1-3.4 4.8-5 8-5 2.4 0 4.1 1.2 5 3-1.4-.3-2.6 0-3.6.9 1.1.3 2 .9 2.6 1.8-1.6 1.7-4 2.5-6.9 2.3-2.3-.2-4-1.3-5.1-3Z"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
          <circle cx="8" cy="10.2" r="1" fill="currentColor" />
        </svg>
      );
    case 'qwen':
      // Clean geometric four-point prism star
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path
            d="M10 2.5 12.2 7.8 17.5 10l-5.3 2.2L10 17.5l-2.2-5.3L2.5 10l5.3-2.2L10 2.5Z"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
          <circle cx="10" cy="10" r="1.35" fill="currentColor" />
        </svg>
      );
    case 'anthropic':
      // Architectural twin strokes
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path d="M7.2 15.5 11 4.5h1.8l3.7 11" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          <path d="m3.5 15.5 3.7-11" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <path d="M9.3 12h4.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      );
    case 'openai':
      // Woven hex knot
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <circle cx="10" cy="10" r="6.2" stroke="currentColor" strokeWidth="1.4" strokeDasharray="3.2 1.8" />
          <circle cx="10" cy="10" r="2.2" stroke="currentColor" strokeWidth="1.4" />
        </svg>
      );
    case 'gemini':
      // Twin-star celestial glint
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path
            d="M10 3.2c.6 3.5 2.3 5.2 6.8 6.8-4.5 1.6-6.2 3.3-6.8 6.8-.6-3.5-2.3-5.2-6.8-6.8 4.5-1.6 6.2-3.3 6.8-6.8Z"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
        </svg>
      );
    case 'zhipu':
      // Crisp lattice seal
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <rect x="4" y="4" width="12" height="12" rx="2.5" stroke="currentColor" strokeWidth="1.5" />
          <path d="M7 7.5h6L7 12.5h6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      );
    case 'kimi':
      // Crescent moon orb
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path
            d="M13.8 14.3A5.8 5.8 0 0 1 8 4.5a5.8 5.8 0 1 0 7.7 8.4 5.9 5.9 0 0 1-1.9 1.4Z"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
        </svg>
      );
    case 'minimax':
      // Double acoustic wave
      return (
        <svg viewBox="0 0 20 20" fill="none" className="size-4" aria-hidden="true">
          <path
            d="M3.5 12.5v-5l3 3.2 3.5-4.2 3.5 4.2 3-3.2v5"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
    case 'requesty':
    case 'runcrate':
      return <Globe className="size-4" aria-hidden="true" />;
    case 'ollama':
    case 'lmstudio':
      return <Cpu className="size-4" aria-hidden="true" />;
    case 'custom':
      return <Server className="size-4" aria-hidden="true" />;
    default:
      return provider ? <Bot className="size-4" aria-hidden="true" /> : <Sparkles className="size-4" aria-hidden="true" />;
  }
}

export function ProviderIcon({
  provider,
  active = false,
  tone = 'muted',
}: {
  provider: string;
  active?: boolean;
  tone?: ProviderHealthTone;
}) {
  const toneClasses = !active
    ? 'border-border/75 bg-muted/65 text-foreground/80'
    : tone === 'ok'
    ? 'border-agri/30 bg-agri/10 text-agri'
    : tone === 'error'
    ? 'border-destructive/30 bg-destructive/10 text-destructive'
    : tone === 'warn'
    ? 'border-ochre/30 bg-ochre/10 text-ochre'
    : 'border-border bg-muted/80 text-foreground';

  return (
    <span
      className={`flex size-8 shrink-0 items-center justify-center rounded-lg border transition-colors duration-150 ${toneClasses}`}
      aria-hidden="true"
    >
      {renderGlyph(provider)}
    </span>
  );
}
