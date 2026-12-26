import { FX } from '../fx/fx.js';
import type { PipeCard, StageDef } from './Pipeline';

/** Cards shown of one stage: at most this many, in the depth and in the fan. */
export const SHOWN = 6;
/** The CSS perspective and the height of the eye, in rem (`.world`). */
const PERSPECTIVE = 75;
const EYE = 50;

/** Where everything stands, in px, for the pointer and for the effects. */
export interface Layout {
  cardWidth: number;
  cardHeight: number;
  gap: number;
  /** How far the camera moved the stages to the side. */
  shift: number;
  /** A narrow screen: one stage stands in front, the stage row moves the camera. */
  camera: boolean;
  /** Distance between two cards of a stack, in rem. */
  depth: number;
  /** How many cards of a stack are visible. */
  visible: number;
  rem: number;
  fan: { left: number; right: number; top: number; bottom: number } | null;
}
export interface View {
  /** The stage in front on a narrow screen. */
  front: number;
  /** The stage whose stack is open like a fan. */
  fan: string | null;
  instant: boolean;
}
export type Lanes = Map<string, PipeCard[]>;

const px = (n: number): string => `${n}px`;
const at = (x: number, y: number, z: number): string => `translate3d(${px(x)},${px(y)},${px(z)})`;
export const cardOf = (pipe: HTMLElement, id: string): HTMLElement | null => pipe.querySelector<HTMLElement>(`[data-card="${CSS.escape(id)}"]`);

interface Sizes {
  rem: number;
  width: number;
  cardHeight: number;
  boxHeight: number;
  stagesHeight: number;
  top: number;
  bottom: number;
  left: number;
}
/** All reads from the page, before any write, so the browser computes the layout once. */
function measure(pipe: HTMLElement): Sizes {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const box = pipe.querySelector<HTMLElement>('.box')!;
  const r = pipe.getBoundingClientRect();
  return {
    rem, width: r.width, top: r.top, bottom: r.bottom, left: r.left,
    cardHeight: parseFloat(getComputedStyle(pipe).getPropertyValue('--ch')) * rem,
    boxHeight: parseFloat(getComputedStyle(box).height),
    stagesHeight: pipe.querySelector<HTMLElement>('.stages')!.offsetHeight,
  };
}

/** The stack fills the space above the front card. Less space: fewer cards. */
function stackOf(s: Sizes, home: boolean): { depth: number; visible: number } {
  const card = s.cardHeight / s.rem;
  const sky = (s.boxHeight - s.stagesHeight - s.cardHeight) / s.rem - 1.3 + (home ? 0 : 2.4);
  const share = Math.min(0.6, Math.max(0.03, sky / (EYE - card)));
  const deepest = (PERSPECTIVE * share) / (1 - share);
  const visible = Math.max(2, Math.min(SHOWN, 1 + Math.floor(deepest / 3.3)));
  return { visible, depth: Math.min(5.8, deepest / (visible - 1)) };
}

function placeFan(s: Sizes, layout: Layout, count: number, x: number) {
  const width = Math.min(s.width, Math.max(layout.cardWidth, 28 * s.rem));
  const left = Math.max(-layout.shift, Math.min(x + (layout.cardWidth - width) / 2, -layout.shift + s.width - width));
  const strip = 2.9 * s.rem + 4;
  const rows = Math.min(count, SHOWN) - 1 + (count > SHOWN ? 1 : 0);
  const base = s.top + s.boxHeight - s.stagesHeight - 0.2 * s.rem;
  const top = base - s.cardHeight - 6 - rows * strip;
  const phone = window.innerWidth < 761;
  // A fan that would go out of the top of the screen moves down.
  const down = Math.max(0, Math.min((phone ? 12 : 74) - top, window.innerHeight - base - (phone ? 90 : 16)));
  // Counted from the corner of the pipeline, so that a scroll of the page does not move it away from the cards.
  layout.fan = { left: left + layout.shift, right: left + layout.shift + width, top: top + down - s.top, bottom: Math.max(s.bottom, base + down) - s.top };
  return { width, y: (i: number): number => down + (i === 0 ? 0 : -(s.cardHeight + 6 + (i - 1) * strip)), left };
}

/** Give every card its place from its stage, its depth in the stack and the mode: normal, fan or camera. */
export function placeCards(pipe: HTMLElement, stages: StageDef[], lanes: Lanes, view: View): Layout | null {
  const s = measure(pipe);
  if (s.width === 0) return null;
  const n = stages.length;
  const gap = 0.875 * s.rem;
  const share = (s.width - gap * (n - 1)) / n;
  const camera = share < 8.4 * s.rem;
  const cardWidth = camera ? Math.min(s.width - 3.6 * s.rem, 17 * s.rem) : share;
  const shift = camera ? Math.round((s.width - cardWidth) / 2 - view.front * (cardWidth + gap)) : 0;
  const { depth, visible } = stackOf(s, pipe.classList.contains('home'));
  const layout: Layout = { cardWidth, cardHeight: s.cardHeight, gap, shift, camera, depth, visible, rem: s.rem, fan: null };

  const box = pipe.querySelector<HTMLElement>('.box')!;
  box.style.transition = view.instant ? 'none' : '';
  box.style.width = px(n * cardWidth + (n - 1) * gap);
  box.style.transform = at(shift, 0, 0);
  pipe.classList.toggle('cam', camera);
  const fanned = view.fan !== null && (lanes.get(view.fan)?.length ?? 0) > 1;
  pipe.classList.toggle('fanned', fanned);

  const more = pipe.querySelector<HTMLElement>('.more')!;
  more.hidden = true;
  stages.forEach((stage, k) => {
    const cards = lanes.get(stage.id) ?? [];
    const x = k * (cardWidth + gap);
    const open = view.fan === stage.id && cards.length > 1;
    const fan = open ? placeFan(s, layout, cards.length, x) : null;
    const empty = pipe.querySelector<HTMLElement>(`[data-empty="${stage.id}"]`);
    if (empty) Object.assign(empty.style, { width: px(cardWidth), left: px(x) });
    cards.slice(0, SHOWN).forEach((card, i) => {
      const el = cardOf(pipe, card.id);
      if (!el) return;
      const seen = i < (fan ? SHOWN : visible);
      const lift = !fan && i === 0 && card.status === 'run' && FX.mode !== 'off' ? -6 : 0;
      const css = el.style;
      css.transition = view.instant ? 'none' : '';
      css.visibility = seen ? 'visible' : 'hidden';
      css.opacity = seen ? '1' : '0';
      css.zIndex = String(50 - i);
      css.width = px(fan ? fan.width : cardWidth);
      css.transform = fan ? at(fan.left, fan.y(i), 3 + i * 0.01) : at(x, lift, -i * depth * s.rem);
      css.setProperty('--k', fan ? '0%' : `${i * 8}%`);
      el.tabIndex = i === 0 || fan ? 0 : -1;
      el.classList.toggle('back', i > 0 && !fan);
      el.classList.toggle('strip', i > 0 && fan !== null);
      el.classList.toggle('fan', fan !== null);
      el.classList.toggle('dim', fanned && !fan);
    });
    if (fan && cards.length > SHOWN) {
      more.hidden = false;
      Object.assign(more.style, { width: px(fan.width), transform: at(fan.left, fan.y(SHOWN), 4) });
    }
  });
  if (view.instant) {
    // Read the layout once, so the next change starts from here.
    void pipe.offsetWidth;
    pipe.querySelectorAll<HTMLElement>('.card, .box').forEach((el) => (el.style.transition = ''));
  }
  return layout;
}

/** The stage under the pointer whose stack can open, or null. An open fan holds the pointer inside its own area. */
export function stageUnder(pipe: HTMLElement, stages: StageDef[], lanes: Lanes, layout: Layout, fan: string | null, x: number, y: number): string | null {
  const f = layout.fan;
  const r = pipe.getBoundingClientRect();
  if (fan && f && x > r.left + f.left - 6 && x < r.left + f.right + 6 && y > r.top + f.top - 8 && y < r.top + f.bottom) return fan;
  if (y < r.top || y > r.bottom || x < r.left || x > r.right) return null;
  const stage = stages[Math.floor((x - r.left - layout.shift) / (layout.cardWidth + layout.gap))];
  const count = stage ? (lanes.get(stage.id)?.length ?? 0) : 0;
  if (!stage || count < 2) return null;
  const scale = 1 / (1 + ((Math.min(count, layout.visible) - 1) * layout.depth) / PERSPECTIVE);
  const top = r.bottom - 2.6 * layout.rem - layout.cardHeight - (EYE * layout.rem - layout.cardHeight) * (1 - scale);
  return y > top ? stage.id : null;
}

const colour = (tone: string): string => getComputedStyle(document.documentElement).getPropertyValue(`--f-${tone}`).trim();

/** A card that changed its stage goes there as plates. `from` is its place before the change. */
export function travel(pipe: HTMLElement, layout: Layout, card: PipeCard, from: DOMRect, stage: number, depth: number, big: boolean): void {
  const el = cardOf(pipe, card.id);
  const r = pipe.getBoundingClientRect();
  const world = pipe.querySelector('.world')!.getBoundingClientRect();
  if (!el || depth >= layout.visible || from.width === 0 || r.bottom < 0 || r.top > window.innerHeight) return;
  if (from.right < world.left || from.left > world.right) return;
  // The place on the screen of a card that stands `depth` cards behind the front one.
  const scale = PERSPECTIVE / (PERSPECTIVE + depth * layout.depth);
  const floor = pipe.querySelector('.stages')!.getBoundingClientRect().top - 0.2 * layout.rem;
  const eye = { x: world.left + world.width / 2, y: floor - EYE * layout.rem };
  const left = r.left + layout.shift + stage * (layout.cardWidth + layout.gap);
  const to = {
    x: eye.x + (left - eye.x) * scale + window.scrollX,
    y: eye.y + (floor - layout.cardHeight - eye.y) * scale + window.scrollY,
    w: layout.cardWidth * scale,
    h: layout.cardHeight * scale,
  };
  if (to.x - window.scrollX > world.right || to.x - window.scrollX + to.w < world.left) return;
  const start = from.top < r.top + 14 ? new DOMRect(from.left, r.top + 14, from.width, from.height) : from;
  el.style.transition = 'none';
  FX.card(el, start, to, colour(card.status), big ? 760 : 520, big ? 320 : 0, () => (el.style.transition = ''));
}

/** The moment of a release: light down the PROD lane, a short shake, then the floor of Done lights up. */
export function playMoment(pipe: HTMLElement): void {
  FX.lane(pipe.querySelector('[data-floor="prod"]'));
  const done = pipe.querySelector('[data-floor="done"]');
  window.setTimeout(() => done?.isConnected && FX.flash(done, colour('done')), 940);
}

/** The first view of a visit: the lanes come down and the cards come from the depth. */
export function assemble(pipe: HTMLElement, settle: () => void): void {
  const cards = [...pipe.querySelectorAll<HTMLElement>('.card')].filter((el) => el.style.visibility === 'visible');
  FX.assemble(pipe);
  cards.forEach((el) => {
    el.style.transition = 'none';
    el.style.opacity = '0';
    el.style.transform += ' translateZ(-420px)';
  });
  void pipe.offsetWidth;
  settle();
  cards.forEach((el, i) => Object.assign(el.style, { transitionDuration: '.5s', transitionDelay: `${i * 12}ms` }));
  window.setTimeout(() => cards.forEach((el) => Object.assign(el.style, { transitionDuration: '', transitionDelay: '' })), 960);
}
