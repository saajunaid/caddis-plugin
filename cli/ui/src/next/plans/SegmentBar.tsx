import { STATUS_LABEL } from '../model';
import { ORDER, type Counts } from './derive';

/** One segment for each step, the done ones first. */
export function SegmentBar({ counts }: { counts: Counts }): JSX.Element {
  const words = ORDER.filter((k) => counts[k] > 0).map((k) => `${counts[k]} ${STATUS_LABEL[k].toLowerCase()}`);
  return (
    <span className="seg" role="img" aria-label={words.join(', ')}>
      {ORDER.flatMap((k) => Array.from({ length: counts[k] }, (_, i) => <i key={`${k}${i}`} className={k} />))}
    </span>
  );
}
