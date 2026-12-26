/** The robot on the page. It stands only where no text and no button is, and hides when there is no free place. */
export const PET: {
  update(facts: { waiting: number; running: number }): void;
  /** Look for a free place again, after the page changed. */
  place(): void;
  show(on: boolean): void;
  theme(theme: string): void;
  /** Read the effects mode again. */
  calm(): void;
  /** One flight, with words for the tooltip. `lane` sends a second picture down the PROD lane. */
  fly(words: string, lane?: { x: number; w: number; rem: number; h: number } | null): void;
  happy(): void;
  /** Make the picture for the PROD lane ready, while the owner reads the question. */
  arm(): void;
  disarm(): void;
  onpress: (() => void) | null;
  onhide: (() => void) | null;
};
