/**
 * Radix `onOpenAutoFocus` handler that focuses the dialog container instead of its first button.
 *
 * Dialogs opened from a keyboard command (Enter in the chat input) otherwise move focus onto a
 * button while the same keystroke is still being delivered, so that key can activate the button
 * (e.g. 取消 in the /clear confirmation, or the first settings tab).
 */
export function focusDialogContainer(event: Event) {
  event.preventDefault();
  const container = event.currentTarget;
  if (container instanceof HTMLElement) container.focus({ preventScroll: true });
}
