// Safe modal dialog helpers with graceful fallback for Safari <15.4 / iOS <15.4 / Firefox <98.
const escapeHandlers = new WeakMap();

function syncBodyLock() {
  if (typeof document === 'undefined') return;
  const active = Boolean(document.querySelector('dialog.dialog-fallback[open]'));
  document.body?.classList.toggle('has-fallback-dialog', active);
}

export function isDialogOpen(node) {
  return Boolean(node && (node.open || node.hasAttribute('open')));
}

export function openDialog(node) {
  if (!node) return;
  if (typeof node.showModal === 'function') {
    try {
      if (!node.open) node.showModal();
      return;
    } catch {
      // Fall through to attribute fallback if browser rejects showModal.
    }
  }
  node.setAttribute('open', '');
  node.classList.add('dialog-fallback');
  syncBodyLock();
  if (!escapeHandlers.has(node)) {
    const onKeyDown = event => {
      if (event.key !== 'Escape') return;
      const cancel = new Event('cancel', {cancelable: true});
      const proceed = node.dispatchEvent(cancel);
      if (proceed) closeDialog(node);
    };
    document.addEventListener('keydown', onKeyDown);
    escapeHandlers.set(node, onKeyDown);
  }
  if (typeof node.focus === 'function') {
    if (!node.hasAttribute('tabindex')) node.setAttribute('tabindex', '-1');
    try { node.focus({preventScroll: true}); } catch {}
  }
}

export function closeDialog(node) {
  if (!node) return;
  const handler = escapeHandlers.get(node);
  if (handler) {
    document.removeEventListener('keydown', handler);
    escapeHandlers.delete(node);
  }
  if (typeof node.close === 'function' && node.open) {
    try { node.close(); } catch {}
  }
  node.removeAttribute('open');
  node.classList.remove('dialog-fallback');
  syncBodyLock();
}
