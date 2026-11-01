import React from 'react';
import { createRoot } from 'react-dom/client';
import { TooltipProvider } from '@/components/ui/tooltip';
import { App } from './App';
import './index.css';

try { document.documentElement.classList.toggle('dark', localStorage.getItem('cc.theme') === 'dark'); }
catch { /* UI preferences are optional; never persist credentials or messages. */ }

createRoot(document.getElementById('root')!).render(
  <React.StrictMode><TooltipProvider><App /></TooltipProvider></React.StrictMode>,
);
