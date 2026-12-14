const COMPOUND_EXTENSIONS = ['.tar.gz', '.tar.bz2', '.tar.xz', '.shp.xml', '.chart.json'];

export function splitFilenameParts(name: string): { basename: string; stem: string; ext: string } {
  const normalized = name.replace(/\\/g, '/');
  const basename = normalized.split('/').pop() || normalized;
  const lower = basename.toLowerCase();
  for (const compound of COMPOUND_EXTENSIONS) {
    if (lower.endsWith(compound) && basename.length > compound.length) {
      return {
        basename,
        stem: basename.slice(0, basename.length - compound.length),
        ext: basename.slice(basename.length - compound.length),
      };
    }
  }
  const dotIdx = basename.lastIndexOf('.');
  if (dotIdx > 0 && basename.length - dotIdx <= 10) {
    return {
      basename,
      stem: basename.slice(0, dotIdx),
      ext: basename.slice(dotIdx),
    };
  }
  return { basename, stem: basename, ext: '' };
}

export function SplitFilename({ name, className }: { name: string; className?: string }) {
  const { basename, stem, ext } = splitFilenameParts(name);
  if (!ext) {
    return <span className={`min-w-0 truncate ${className ?? ''}`}>{stem}</span>;
  }
  return (
    <span className={`inline-flex min-w-0 max-w-full items-baseline ${className ?? ''}`}>
      <span className="sr-only select-none">{basename}</span>
      <span aria-hidden="true" className="min-w-0 truncate">{stem}</span>
      <span aria-hidden="true" className="shrink-0">{ext}</span>
    </span>
  );
}
