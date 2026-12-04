import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, MapPin, Search, X } from 'lucide-react';
import { Input } from '@/components/ui/input';
import { apiRequest } from '@/lib/api';
import type { MapLocation } from '@/types/map';

export interface PlaceSuggestion {
  name: string;
  address: string;
  latitude: number;
  longitude: number;
}

interface MapSearchBarProps {
  sid: string;
  onLocate: (location: MapLocation) => void;
  isOpen?: boolean;
  onClose?: () => void;
}

export function MapSearchBar({ sid, onLocate, isOpen = true }: MapSearchBarProps) {
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState<PlaceSuggestion[]>([]);
  const [loading, setLoading] = useState(false);
  const [showDropdown, setShowDropdown] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const debounceTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const reqSeqRef = useRef(0);

  // Cancel pending timers/requests on unmount or session change
  useEffect(() => {
    return () => {
      if (debounceTimer.current) clearTimeout(debounceTimer.current);
      abortRef.current?.abort();
      reqSeqRef.current += 1;
    };
  }, [sid]);

  // Click outside to close dropdown
  useEffect(() => {
    const handlePointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setShowDropdown(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, []);

  const doSearch = useCallback(async (text: string) => {
    const trimmed = text.trim();
    if (trimmed.length < 2) {
      abortRef.current?.abort();
      reqSeqRef.current += 1;
      setSuggestions([]);
      setShowDropdown(false);
      setLoading(false);
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;
    setLoading(true);

    try {
      const resp = await apiRequest(`/api/map-search/${encodeURIComponent(sid)}/suggest?q=${encodeURIComponent(trimmed)}`, {
        signal: controller.signal,
      });
      if (seq !== reqSeqRef.current || controller.signal.aborted) return;
      const results: PlaceSuggestion[] = (resp as any)?.results || [];
      setSuggestions(results);
      setShowDropdown(results.length > 0);
    } catch {
      if (seq === reqSeqRef.current && !controller.signal.aborted) {
        setSuggestions([]);
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [sid]);

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    setQuery(val);
    if (debounceTimer.current) clearTimeout(debounceTimer.current);
    debounceTimer.current = setTimeout(() => {
      void doSearch(val);
    }, 280);
  };

  const handleSelect = (item: PlaceSuggestion) => {
    setShowDropdown(false);
    setQuery(item.name);
    onLocate({
      source: 'nominatim',
      description: item.name,
      address: item.address,
      latitude: item.latitude,
      longitude: item.longitude,
      accuracyM: null,
    });
  };

  const handleSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (debounceTimer.current) clearTimeout(debounceTimer.current);
    if (suggestions.length > 0) {
      handleSelect(suggestions[0]);
    } else {
      void doSearch(query);
    }
  };

  if (!isOpen) return null;

  return (
    <div ref={containerRef} className="relative z-[1050] flex flex-col items-start">
      <form
        onSubmit={handleSubmit}
        className="flex h-9 items-center rounded-lg border border-border/90 bg-card/95 pl-3 pr-1 shadow-md backdrop-blur transition-colors focus-within:border-foreground/45"
      >
        <Input
          ref={inputRef}
          type="text"
          aria-label="搜索地点"
          className="h-8 w-40 sm:w-48 border-0 rounded-none bg-transparent pl-0 pr-1.5 text-xs shadow-none placeholder:text-muted-foreground focus-visible:ring-0 focus-visible:ring-offset-0"
          placeholder="搜索地点"
          value={query}
          onChange={handleChange}
          onFocus={() => {
            if (suggestions.length > 0) setShowDropdown(true);
          }}
        />
        {loading && (
          <Loader2 className="mr-1.5 h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" />
        )}
        {!loading && query && (
          <button
            type="button"
            aria-label="清空搜索"
            className="mr-1 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
            onClick={() => {
              setQuery('');
              setSuggestions([]);
              setShowDropdown(false);
              inputRef.current?.focus();
            }}
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
        <button
          type="submit"
          aria-label="搜索"
          title="搜索"
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <Search className="h-3.5 w-3.5" />
        </button>
      </form>

      {showDropdown && suggestions.length > 0 && (
        <div className="absolute top-10 left-0 max-h-72 w-64 sm:w-72 overflow-y-auto rounded-xl border border-border bg-card/98 py-1 shadow-xl backdrop-blur">
          {suggestions.map((item, idx) => (
            <button
              key={`${item.name}-${idx}`}
              type="button"
              className="group flex w-full items-start gap-2 border-b border-border/40 px-3 py-2 text-left transition-colors last:border-b-0 hover:bg-muted/70"
              onClick={() => handleSelect(item)}
            >
              <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground group-hover:text-seal" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-xs font-medium text-foreground">{item.name}</div>
                {item.address && (
                  <div className="mt-0.5 line-clamp-1 text-[11px] text-muted-foreground">
                    {item.address}
                  </div>
                )}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
