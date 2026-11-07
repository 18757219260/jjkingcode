import { useCallback, useEffect, useRef, useState } from 'react';
import { Search, X, Loader2 } from 'lucide-react';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { apiRequest } from '@/lib/api';
import type { MapLocation } from '@/types/map';
import { gcjToWgs } from '@/lib/mapCoordinates';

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

export function MapSearchBar({ sid, onLocate, isOpen = true, onClose }: MapSearchBarProps) {
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState<PlaceSuggestion[]>([]);
  const [loading, setLoading] = useState(false);
  const [showDropdown, setShowDropdown] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const debounceTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Focus input when opened
  useEffect(() => {
    if (isOpen) {
      inputRef.current?.focus();
    }
  }, [isOpen]);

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
      setSuggestions([]);
      setShowDropdown(false);
      return;
    }

    setLoading(true);

    // Query backend search suggest endpoint (supports Tianditu and Nominatim)
    try {
      const resp = await apiRequest(`/api/map-search/${encodeURIComponent(sid)}/suggest?q=${encodeURIComponent(trimmed)}`);
      const results: PlaceSuggestion[] = (resp as any)?.results || [];
      setSuggestions(results);
      setShowDropdown(results.length > 0);
    } catch {
      setSuggestions([]);
    } finally {
      setLoading(false);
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
    <div ref={containerRef} className="relative z-[1050] flex flex-col items-end">
      {/* Search Input Bar (Figure 4) */}
      <form
        onSubmit={handleSubmit}
        className="flex h-9 items-center rounded border border-blue-500 bg-background shadow-md overflow-hidden"
      >
        <div className="relative flex items-center">
          <Input
            ref={inputRef}
            type="text"
            className="h-9 w-60 sm:w-72 border-0 rounded-none bg-transparent px-3 text-xs placeholder:text-muted-foreground focus-visible:ring-0 focus-visible:ring-offset-0"
            placeholder="搜索地点并定位"
            value={query}
            onChange={handleChange}
            onFocus={() => {
              if (suggestions.length > 0) setShowDropdown(true);
            }}
          />
          {loading && (
            <Loader2 className="absolute right-2 h-3.5 w-3.5 animate-spin text-muted-foreground" />
          )}
          {!loading && query && (
            <button
              type="button"
              className="absolute right-2 text-muted-foreground hover:text-foreground p-0.5"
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
        </div>
        <Button
          type="submit"
          size="sm"
          className="h-9 rounded-none border-l border-blue-500 bg-white dark:bg-zinc-800 text-foreground px-4 text-xs font-normal hover:bg-neutral-100 dark:hover:bg-zinc-700 shadow-none transition-colors"
        >
          搜索
        </Button>
      </form>

      {/* Dropdown Suggestions (Figure 5) */}
      {showDropdown && suggestions.length > 0 && (
        <div className="absolute top-10 right-0 w-72 sm:w-80 max-h-72 overflow-y-auto rounded-md border border-neutral-200 bg-white/98 dark:bg-zinc-900/98 dark:border-zinc-800 shadow-xl backdrop-blur py-1">
          {suggestions.map((item, idx) => (
            <button
              key={`${item.name}-${idx}`}
              type="button"
              className="w-full text-left px-3 py-2 border-b border-neutral-100 dark:border-zinc-800/60 last:border-b-0 hover:bg-neutral-100 dark:hover:bg-zinc-800/80 transition-colors cursor-pointer group"
              onClick={() => handleSelect(item)}
            >
              <div className="font-semibold text-xs text-neutral-900 dark:text-zinc-100 group-hover:text-primary transition-colors">
                {item.name}
              </div>
              {item.address && (
                <div className="text-[11px] text-neutral-500 dark:text-zinc-400 mt-0.5 line-clamp-1">
                  {item.address}
                </div>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
