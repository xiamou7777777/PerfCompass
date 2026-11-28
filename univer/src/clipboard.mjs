// Clipboard boundary adapter: keep SDK generation, permissions and selection handling intact.
export const PLAIN_COPY_KEY = 'pd_univer_copy_plain';
export function readPlainCopyPreference(storage) {
  try { return storage.getItem(PLAIN_COPY_KEY) === '1'; } catch { return false; }
}
export function savePlainCopyPreference(storage, value) {
  try { storage.setItem(PLAIN_COPY_KEY, value ? '1' : '0'); } catch { /* The current tab still works. */ }
}
export function createClipboardAdapter(delegate, isPlainCopy) {
  return {
    get supportClipboard() { return delegate.supportClipboard; },
    write(text, html, customData) {
      // Plain TSV keeps the displayed content and row/column separators. No HTML or
      // internal formula/style MIME data reaches Excel/Feishu in this mode.
      return isPlainCopy() ? delegate.writeText(text) : delegate.write(text, html, customData);
    },
    writeText(text) { return delegate.writeText(text); },
    read() { return delegate.read(); },
    readText() { return delegate.readText(); },
    dispose() { delegate.dispose(); },
  };
}
