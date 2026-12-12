import { create } from 'zustand';
import { useChatStore } from './useChatStore';

export interface LightboxImageItem {
  src: string;
  alt: string;
  downloadUrl?: string;
}

interface ImageLightboxState {
  item: LightboxImageItem | null;
  open: (item: LightboxImageItem) => void;
  close: () => void;
}

export const useImageLightboxStore = create<ImageLightboxState>((set) => ({
  item: null,
  open: (item) => set({ item }),
  close: () => set({ item: null }),
}));

export function openImageLightbox(item: LightboxImageItem): void {
  useImageLightboxStore.getState().open(item);
}

useChatStore.subscribe((state, previous) => {
  if (state.identityVersion !== previous.identityVersion) {
    useImageLightboxStore.getState().close();
  }
});
