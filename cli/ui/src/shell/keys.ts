/** True when the event target takes text: keys then belong to the field, not to the page. */
export const isTyping = (t: EventTarget | null): boolean => t instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName);
