/** Part 3: the search dialog. The shell mounts it when it is open: Ctrl K or the button in the top line. */
export default function Search({ onClose }: { onClose: () => void }): JSX.Element {
  return (
    <div id="find" onClick={onClose}>
      <div className="fb" role="dialog" aria-modal="true" aria-label="Search">
        <p className="q" style={{ padding: '1rem' }}>The search is not built yet. Press Esc.</p>
      </div>
    </div>
  );
}
