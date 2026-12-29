/** Hash addresses of the hub, with no React so the hub can build them too. */
export const href = (...parts: string[]): string => `#/${parts.map(encodeURIComponent).join('/')}`;
export const itemHref = (id: string): string => href('item', id);
export const planHref = (id: string, step?: string): string => (step === undefined ? href('plan', id) : href('plan', id, step));
export const stageHref = (stage: string): string => href('stage', stage);
