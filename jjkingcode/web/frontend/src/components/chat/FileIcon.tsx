import {
  FileText,
  FileCode,
  FileArchive,
  FileSpreadsheet,
  Image as ImageIcon,
  FileCheck,
  File,
  FilePenLine,
  Folder,
} from 'lucide-react';

export function PythonIcon({ className = 'h-4 w-4 shrink-0' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <path
        d="M11.9 2c-3.1 0-4.9 1.4-4.9 3.5v2.6h5v.7H5V12c0 2.2 1.8 3.5 4.9 3.5h1.2v-1.7c0-1.8 1.4-3.3 3.3-3.3h3.5v-1.7c0-2.1-1.8-3.5-4.9-3.5h-1.1V2z"
        fill="#387eb8"
      />
      <circle cx="9.2" cy="4.5" r="0.8" fill="#ffffff" />
      <path
        d="M12.1 22c3.1 0 4.9-1.4 4.9-3.5v-2.6h-5v-.7h7V12c0-2.2-1.8-3.5-4.9-3.5h-1.2v1.7c0 1.8-1.4 3.3-3.3 3.3H6.1v1.7c0 2.1 1.8 3.5 4.9 3.5h1.1V22z"
        fill="#10b981"
      />
      <circle cx="14.8" cy="19.5" r="0.8" fill="#ffffff" />
    </svg>
  );
}

export function FileIcon({
  filename,
  isDirectory = false,
  className = 'h-4 w-4 shrink-0',
}: {
  filename: string;
  isDirectory?: boolean;
  className?: string;
}) {
  if (isDirectory) {
    return <Folder className={`${className} text-amber-500 fill-amber-500/20`} />;
  }

  const ext = filename.toLowerCase().split('.').pop() ?? '';

  if (['py', 'pyw', 'pyc'].includes(ext)) {
    return <PythonIcon className={className} />;
  }

  if (['md', 'markdown'].includes(ext)) {
    return <FilePenLine className={`${className} text-amber-600 dark:text-amber-500`} />;
  }

  if (['txt', 'log'].includes(ext)) {
    return <FileText className={`${className} text-slate-500`} />;
  }

  if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'svg'].includes(ext)) {
    return <ImageIcon className={`${className} text-sky-500`} />;
  }

  if (['geojson', 'kml', 'gpx', 'shp', 'gpkg'].includes(ext)) {
    return <FileCode className={`${className} text-teal-600 dark:text-teal-400`} />;
  }

  if (['json', 'js', 'ts', 'jsx', 'tsx', 'html', 'css', 'nc', 'h5', 'hdf', 'npy', 'npz'].includes(ext)) {
    return <FileCode className={`${className} text-blue-500`} />;
  }

  if (['csv', 'xlsx', 'xls', 'tsv', 'parquet'].includes(ext)) {
    return <FileSpreadsheet className={`${className} text-emerald-600 dark:text-emerald-500`} />;
  }

  if (['zip', 'tar', 'gz', '7z', 'rar', 'bz2'].includes(ext)) {
    return <FileArchive className={`${className} text-amber-600`} />;
  }

  if (['pdf', 'docx', 'doc', 'pptx', 'ppt'].includes(ext)) {
    return <FileCheck className={`${className} text-rose-500`} />;
  }

  return <File className={`${className} text-muted-foreground`} />;
}
