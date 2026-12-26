export type EffectsMode = 'full' | 'calm' | 'off';
export interface PageRect {
  x: number;
  y: number;
  w: number;
  h: number;
}
/** The page effects. The page below is always in its end state: `finish` only takes the plates away. */
export const FX: {
  /** Full effects, and the system does not ask for less motion. */
  on(): boolean;
  reduced(): boolean;
  readonly mode: EffectsMode;
  /** Change the mode. Running effects end, but only when the mode really changes. */
  set(mode: EffectsMode): void;
  finish(): void;
  /** `el` unfolds in plates from the thing that was pressed. */
  unfold(from: DOMRect, el: Element, color: string): void;
  /** A card goes to its new place in plates. `to` is in page coordinates. */
  card(el: HTMLElement, from: DOMRect, to: PageRect, color: string, ms: number, delay?: number, end?: () => void): void;
  /** Light down one lane, then a short shake of that lane. */
  lane(floor: Element | null): void;
  flash(floor: Element | null, color: string): void;
  assemble(pipe: Element): void;
};
