export {};

declare global {
  interface Window {
    /** Set by caddis.js: the robot engine. Only pet.js uses it. */
    Caddis: { mount(host: Element, options: Record<string, unknown>): unknown };
  }
}
